// Compact Viewer panel for the Omarchy EMS controller.
// Communication is through the monitor backend proxy and dedicated tunnel.
// Stored-reference editing does not itself write inverter registers.
import {
  emsControllerStatus, emsControllerConfiguration,
  emsControllerSaveConfiguration, emsControllerAction,
} from "./api.js";
import {createRefreshScheduler} from "./refresh-scheduler.js";

const REFRESH_MS = 5000;
let refreshScheduler = null;
const DEFAULT_BOUNDS = {
  gdes_w: {min: -500, max: 400},
  blo_w: {min: -200, max: 400},
  bup_w: {min: 0, max: 400},
};
const state = {
  open: false,
  loaded: false,
  online: null,
  status: null,
  events: [],
  configuration: null,
  editing: false,
  dirty: false,
  busy: false,
  actionBusy: false,
  reconciling: false,
  statusInFlight: false,
  statusSeq: 0,
  statusController: null,
  panelStatusSignature: null,
  needsConfiguration: true,
  configurationSignature: null,
  drafts: {},
  message: "",
  error: "",
  timer: null,
  sections: {},
  elements: {},
};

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

function fmtValue(value, unit = "") {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number" && Number.isFinite(value)) {
    const text = Number.isInteger(value) ? String(value) :
      (Math.abs(value) >= 100 ? value.toFixed(1) : value.toFixed(2));
    return unit ? `${text} ${unit}` : text;
  }
  return unit ? `${value} ${unit}` : String(value);
}

function fmtTime(value) {
  if (!value) return "—";
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return String(value);
  return new Date(parsed).toLocaleString();
}

function modeLabel(value, label) {
  if (value === null || value === undefined) return "—";
  return label ? `${value} · ${label}` : String(value);
}

function executionStateInfo(controller) {
  const execution = controller?.execution || {};
  const currentStatus = execution.current_status || {};
  const rawState = currentStatus.state || execution.state || "monitoring";
  const readiness = execution.optional_operation_readiness || {};
  const readinessContractValid = readiness.contract === "ems_optional_operation_readiness_v1";
  const readinessBlockersValid = Array.isArray(readiness.blockers) &&
    readiness.blockers.length === 0;
  const authorization = execution.authorization || {};
  const ownership = execution.ownership || {};
  const supervision = readiness.supervision || {};
  const supervisionOk = supervision.healthy === true && supervision.fresh === true;
  const generationOk = Number.isInteger(readiness.generation) &&
    readiness.generation >= 0;
  const regulationConfirmed = Boolean(
    rawState === "active_regulation" &&
    execution.active_regulation === true &&
    execution.regulation_confirmed === true &&
    execution.restoration_required === true &&
    execution.recovery_required !== true &&
    execution.restoration_failed !== true &&
    authorization.valid === true &&
    ownership.held === true &&
    ownership.mode === "autonomous_control" &&
    typeof ownership.owner_id === "string" &&
    ownership.owner_id.trim().length > 0 &&
    readinessContractValid &&
    readiness.ready === true &&
    readinessBlockersValid &&
    readiness.regulation_confirmed === true &&
    readiness.active_regulation === true &&
    readiness.state === "active_regulation" &&
    readiness.authorization_valid === true &&
    readiness.ownership_held === true &&
    readiness.ownership_mode === "autonomous_control" &&
    typeof readiness.owner_id === "string" &&
    readiness.owner_id.trim().length > 0 &&
    readiness.owner_id === ownership.owner_id &&
    generationOk &&
    readiness.recovery_obligation_present === false &&
    readiness.restoration_failed === false &&
    readiness.normal_restoration_obligation_present === true &&
    supervisionOk &&
    typeof readiness.last_successful_supervision_at === "string" &&
    readiness.last_successful_supervision_at.trim().length > 0);
  const activeUnconfirmed = rawState === "active_regulation" && !regulationConfirmed;
  const readinessBlockers = Array.isArray(readiness.blockers)
    ? readiness.blockers.map(item => String(item)) : [];
  const labels = {
    monitoring: "Monitoring",
    starting: "Starting",
    activating: "Activating",
    active_regulation: "Active regulation",
    paused: "Paused",
    manual_ownership: "Manual ownership",
    recovering: "Recovering",
    communication_lost: "Communication lost",
    fault: "Fault / blocked",
    recovery_required: "Recovery required",
    restoring: "Restoring",
    ready: "Ready",
    blocked: "Blocked",
  };
  const fallbackTone = rawState === "active_regulation" ? "good" :
    rawState === "monitoring" || rawState === "ready" ? "good" :
    ["paused", "manual_ownership"].includes(rawState) ? "warning" :
    ["recovering", "communication_lost", "fault", "recovery_required",
      "blocked"].includes(rawState) ? "danger" : "warning";
  let label = currentStatus.state_label || execution.state_label ||
    labels[rawState] || rawState;
  let tone = currentStatus.tone || fallbackTone;
  if (activeUnconfirmed) {
    label = "Active regulation unconfirmed";
    tone = execution.recovery_required || execution.restoration_failed
      ? "danger" : "warning";
  }
  return {
    state: rawState,
    label,
    tone,
    regulationConfirmed,
    activeUnconfirmed,
    readinessBlockers,
    historicalOnly: Boolean(currentStatus.historical_only),
    historicalState: currentStatus.historical_state || execution.state,
    historicalReason: currentStatus.historical_reason || execution.reason,
    currentStatus,
    summary: currentStatus.summary || "",
    previousAttempt: currentStatus.historical_attempt ||
      execution.supervised_attempt || null,
    execution,
    configured: Boolean(execution.configured),
    enabled: Boolean(execution.enabled),
    supervised: Boolean(execution.supervised_commissioning ||
      execution.execution_mode === "supervised_commissioning"),
  };
}

function publicationFor(controller) {
  return controller?.status_publication || null;
}

function publicationIsFresh(controller) {
  const publication = publicationFor(controller);
  return Boolean(publication && publication.fresh === true);
}

function controlsAreStale() {
  const status = state.status || {};
  const controller = status.controller || null;
  if (!controller || state.online !== true) return true;
  if (status.transient_timeout || status.persistent_timeout) return true;
  return !publicationIsFresh(controller);
}

function actionAvailability(execution, action) {
  const entry = execution?.actions?.[action] || {};
  if (entry.available) return {available: true, reason: ""};
  const reasons = {
    execution_disabled: "Autonomous execution is disabled by configuration",
    commissioning_requirements_unresolved:
      "Commissioning requirements are unresolved; execution remains locked",
    authorization_missing: "Autonomous authorization file is missing",
    authorization_invalid: "Autonomous authorization is invalid",
    authorization_expired: "Autonomous authorization has expired",
    authorization_scope_mismatch: "Autonomous authorization scope is invalid",
    supervised_commissioning_requirements_unresolved:
      "Supervised commissioning requirements are unresolved",
    supervised_activation_already_attempted:
      "Single supervised activation attempt already consumed; fresh operator authorization required",
    single_activation_attempt_consumed:
      "Single supervised activation attempt already consumed; fresh operator authorization required",
    supervised_commissioning_only_supports_start:
      "Supervised commissioning mode supports Start EMS and Stop & Restore only",
    already_active_or_recovery_required: "Not available in the current state",
    preflight_blocked: "Preflight conditions are not met",
    not_active: "EMS is not active",
    write_budget_reserved_for_restoration:
      "Activation would consume the write reserve for Stop & Restore",
    no_pending_reference_change: "Stored reference already matches the active applied profile",
    restoration_not_available: "No captured restoration obligation is available",
    no_unresolved_write: "No unresolved write requires reconciliation",
  };
  return {
    available: false,
    reason: reasons[entry.reason] || entry.reason ||
      "Action is not available in the current execution state",
    blockers: Array.isArray(entry.blockers) ? entry.blockers : [],
  };
}

function sanitizeMessage(error, fallback) {
  const message = typeof error?.message === "string" ? error.message.trim() : "";
  if (!message || message.includes("{") || message.includes("}") ||
      /^HTTP \d+/i.test(message)) return fallback;
  return message;
}

function openManualControlPanel() {
  const panel = document.getElementById("inverter-control-panel");
  if (panel?.hidden) document.getElementById("control-open")?.click();
}

async function runExecutionAction(action, label, {
  confirmText = "", openManual = false, payload = {},
} = {}) {
  if (state.actionBusy || state.reconciling) return;
  const stale = controlsAreStale();
  if (stale && action !== "stop-restore") {
    state.error = "Authoritative status is stale; wait for a fresh status before using this control.";
    state.message = "";
    render();
    return;
  }
  if (confirmText && !window.confirm(confirmText)) return;
  state.actionBusy = true;
  state.message = "";
  state.error = "";
  render();
  try {
    const result = await emsControllerAction(action, payload);
    if (result?.request_status !== "success") {
      throw new Error(result?.message || `${label} was refused`);
    }
    state.message = result.message || `${label} complete`;
    if (openManual || action === "manual-control") openManualControlPanel();
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
  } catch (error) {
    state.error = sanitizeMessage(error, `${label} could not be completed`);
  } finally {
    state.actionBusy = false;
    await refreshStatus();
  }
}

function configValues() {
  const desired = state.configuration?.configuration?.desired ||
    state.status?.controller?.configuration?.desired ||
    state.status?.controller?.profile?.desired || {};
  const actual = state.status?.controller?.configuration?.actual || {};
  return {desired, actual};
}

function differenceFields() {
  const differences = state.status?.controller?.configuration?.differences || [];
  return new Set(differences.map(item => item.field));
}

function profileSummary(controller) {
  const configuration = controller?.configuration || {};
  const actual = configuration.actual || {};
  const desired = configuration.desired || controller?.profile?.desired || {};
  const values = {
    mode: actual.mode ?? desired.mode,
    gdes_w: actual.gdes_w ?? desired.gdes_w,
    blo_w: actual.blo_w ?? desired.blo_w,
    bup_w: actual.bup_w ?? desired.bup_w,
  };
  if ([values.mode, values.gdes_w, values.blo_w, values.bup_w]
      .some(value => value === null || value === undefined)) return "";
  const modeName = values.mode === 3 ? "Passive" : "Mode";
  return `${modeName} ${values.mode} / ${values.gdes_w} / ${values.blo_w} / ${values.bup_w}`;
}

function ownershipSummary(controller) {
  const execution = controller?.execution || {};
  const own = execution.ownership || {};
  const snapshot = controller?.acquisition?.snapshot || {};
  const localOwnership = snapshot.ownership || {};
  const lease = localOwnership.lease || {};
  const leaseMode = lease.mode || null;
  const leaseOwner = lease.owner_id || null;
  const manualActive = Boolean(
    localOwnership.local_acquisition_paused_for_manual ||
    leaseMode === "manual_control" ||
    leaseMode === "diagnostics_reserved" ||
    String(leaseOwner || "").startsWith("viewer-manual-control"));
  const autonomousHeld = Boolean(own.held);
  if (manualActive) {
    return {
      mode: "manual",
      text: `Control ownership: manual control active (${leaseOwner || "operator"}) · local acquisition paused · autonomous EMS ownership ${autonomousHeld ? "still held" : "released/not active"}`,
    };
  }
  if (autonomousHeld) {
    return {
      mode: "autonomous",
      text: `Control ownership: autonomous EMS controller (${own.owner_id || "controller"}) · gateway command lease ${own.gateway_lease?.lease_id ? "active" : "not recorded"} · local read-only acquisition continues · manual control inactive`,
    };
  }
  if (leaseMode === "local_acquisition") {
    return {
      mode: "local",
      text: "Control ownership: local acquisition only (read-only) · autonomous EMS ownership released/not active · manual control inactive",
    };
  }
  if (leaseMode) {
    return {
      mode: "other",
      text: `Control ownership: ${leaseMode} (${leaseOwner || "unknown"}) · autonomous EMS ownership ${autonomousHeld ? "held" : "released/not active"} · manual control ${manualActive ? "active" : "inactive"}`,
    };
  }
  return {mode: "unknown", text: "Control ownership: status unavailable"};
}

function renderSummary() {
  const node = document.getElementById("ems-controller-summary");
  if (!node) return;
  const title = document.getElementById("ems-controller-title");
  const subtitle = document.getElementById("ems-controller-subtitle");
  const status = state.status || {};
  const controller = status.controller || null;
  const executionInfo = executionStateInfo(controller);
  const profile = profileSummary(controller);
  const overall = controller?.overall_status || "unknown";
  const publication = publicationFor(controller);
  const stalePublication = Boolean(controller && !publicationIsFresh(controller));
  let summary = "Checking…";
  let heading = "EMS Controller";
  let sub = "Loading controller state…";
  if (state.reconciling) {
    summary = "Reconciling fresh status…";
    heading = "EMS Controller · reconciling";
    sub = "Fetching fresh authoritative status before enabling mutating controls; live acquisition and safety status continue.";
  } else if (state.online === true && controller && stalePublication) {
    summary = `Status stale · last ${executionInfo.label}`;
    heading = `EMS Controller · stale evaluated state · last ${executionInfo.label}`;
    sub = `Last authoritative evaluation ${fmtTime(publication?.evaluated_at)} ` +
      `(age ${fmtValue(publication?.age_s, "s")} / max ${fmtValue(publication?.max_age_s, "s")}) · ` +
      "mutating controls disabled · emergency Stop & Restore remains available with live controller validation";
  } else if (state.online === true && controller) {
    if (executionInfo.regulationConfirmed) {
      summary = `Active regulation${profile ? ` · ${profile}` : ""} · ${overall === "matches" ? "matches" : overall}`;
      heading = `EMS Controller · ${executionInfo.label}${executionInfo.supervised ? " · supervised" : ""}`;
      sub = `${executionInfo.supervised ? "Supervised commissioning" : "Autonomous Fixed Passive"} active${profile ? ` · ${profile}` : ""} · autonomous control ownership · ${overall === "matches" ? "matches stored reference" : `stored reference ${overall}`}`;
    } else if (executionInfo.activeUnconfirmed) {
      summary = `Active regulation NOT confirmed${profile ? ` · ${profile}` : ""} · ${overall === "matches" ? "matches" : overall}`;
      heading = `EMS Controller · ${executionInfo.label}${executionInfo.supervised ? " · supervised" : ""}`;
      const blockers = executionInfo.readinessBlockers.length
        ? ` · blockers: ${executionInfo.readinessBlockers.join(", ")}`
        : " · optional operation readiness unavailable";
      sub = `Persisted active state is unconfirmed/fail-closed${blockers} · mutating controls require fresh controller validation`;
    } else if (executionInfo.historicalOnly) {
      summary = `${executionInfo.label} · previous attempt historical`;
      heading = `EMS Controller · ${executionInfo.label}${executionInfo.supervised ? " · supervised" : ""}`;
      sub = `Previous supervised attempt is historical · no active regulation · current preflight ${execution.start_readiness?.ready ? "ready" : "blocked"}`;
    } else {
      summary = `${executionInfo.label}${executionInfo.configured ? " · monitoring" : " · not commissioned"} · ${overall === "matches" ? "matches" : overall}`;
      heading = `EMS Controller · ${executionInfo.label}${executionInfo.supervised ? " · supervised" : ""}`;
      sub = executionInfo.state === "manual_ownership"
        ? "Manual control ownership · autonomous writes stopped · restoration obligation preserved"
        : executionInfo.configured
          ? `No active regulation · autonomous control ownership ${controller?.execution?.ownership?.held ? "held" : "not held"}`
          : "Monitoring only · autonomous execution not commissioned/enabled · local read-only acquisition";
    }
  } else if (status.transient_timeout && controller) {
    summary = `Status timeout · last ${executionInfo.label}`;
    heading = `EMS Controller · transient status timeout · last known ${executionInfo.label}`;
    sub = `Status request timed out; showing last known state from ${fmtTime(status.last_success_at)} · mutating controls disabled · emergency Stop & Restore remains available with live controller validation`;
  } else if (status.persistent_timeout && controller) {
    summary = `Controller unreachable · last ${executionInfo.label}`;
    heading = `EMS Controller · status unreachable · last known ${executionInfo.label}`;
    sub = `Persistent Viewer status timeout since ${fmtTime(status.last_success_at)} · last known state shown separately · emergency Stop & Restore remains available with live controller validation`;
  } else if (state.online === false) {
    summary = status.configured === false ? "Not configured" : "Offline";
    heading = "EMS Controller";
    sub = status.configured === false
      ? "EMS Controller proxy is not configured for this Viewer"
      : `Controller unreachable · ${status.error?.message || "no response"}`;
  }
  node.textContent = summary;
  if (title) title.textContent = heading;
  if (subtitle) subtitle.textContent = sub;
}

function valueRow(label, stored, actual, unit, differs, key = null) {
  const row = el("div", {
    className: `ems-value-row${differs ? " ems-diff" : ""}`,
    dataset: key ? {field: key} : {},
  });
  row.append(el("span", {className: "ems-value-label"}, label));
  row.append(el("strong", {className: "ems-value-stored"}, fmtValue(stored, unit)));
  row.append(el("strong", {className: "ems-value-actual"}, fmtValue(actual, unit)));
  row.append(el("span", {
    className: `ems-match-badge${differs ? " differs" : " matches"}`,
  }, differs ? "DIFFERS" :
    (actual === null || actual === undefined ? "UNAVAILABLE" : "MATCHES")));
  return row;
}

function collapsible(host, key, title, builder, {open = null} = {}) {
  const details = el("details", {className: "ems-collapsible", dataset: {section: key}});
  if (open !== null ? open : Boolean(state.sections[key])) details.open = true;
  details.addEventListener("toggle", () => {
    state.sections[key] = details.open;
  });
  details.append(el("summary", {}, title));
  const body = el("div", {className: "ems-collapsible-body"});
  builder(body);
  details.append(body);
  host.append(details);
  return details;
}

function hasActiveProfileContract(controller) {
  const execution = controller?.execution;
  return Boolean(execution && typeof execution === "object" &&
    Object.prototype.hasOwnProperty.call(execution, "active_profile") &&
    execution.actions &&
    Object.prototype.hasOwnProperty.call(execution.actions, "activate-reference"));
}

function renderEditor(container, {staleControls = false, legacyController = false} = {}) {
  const {desired} = configValues();
  const bounds = state.configuration?.configuration?.editable_bounds || DEFAULT_BOUNDS;
  const form = el("form", {className: "ems-config-form", id: "ems-config-form"});
  const grid = el("div", {className: "ems-config-grid"});
  const fieldDefs = [
    ["gdes_w", "Gdes", "W", false],
    ["blo_w", "Blo", "W", false],
    ["bup_w", "Bup", "W", false],
    ["mode", "Mode", "", true],
    ["timeout_s", "Timeout", "s", true],
    ["timeout_action", "Action", "", true],
  ];
  const inputs = {};
  for (const [key, label, unit, fixed] of fieldDefs) {
    const wrapper = el("label", {className: "ems-config-field"});
    wrapper.append(el("span", {}, `${label}${unit ? ` (${unit})` : ""}`));
    const draftValue = Object.prototype.hasOwnProperty.call(state.drafts, key)
      ? state.drafts[key] : null;
    const input = el("input", {
      type: "number", step: "1", name: key,
      value: draftValue !== null ? draftValue : (desired[key] ?? ""),
      ...((fixed || staleControls || legacyController) ? {disabled: "disabled"} : {}),
    });
    if (bounds[key]) {
      input.min = bounds[key].min;
      input.max = bounds[key].max;
      input.title = legacyController
        ? "Disabled: controller does not advertise active-profile/pending-reference contract; coordinate controller deployment"
        : staleControls
          ? "Disabled while authoritative status is stale/timeout"
          : `${label} reviewed bounds ${bounds[key].min}..${bounds[key].max} ${unit}`;
      input.addEventListener("input", () => {
        state.dirty = true;
        state.editing = true;
        state.drafts[key] = input.value;
        state.message = "";
      });
    }
    inputs[key] = input;
    wrapper.append(input);
    grid.append(wrapper);
  }
  form.append(grid);
  form.append(el("p", {className: "ems-hint"},
    "Mode 3, timeout 0 and action 0 are fixed by the Fixed Passive profile. " +
    (legacyController
      ? "Stored-reference editing is disabled: this controller lacks the active-profile/pending-reference contract. Saving here would immediately change controller supervision semantics without explicit activation. Coordinate compatible controller deployment first."
      : staleControls
      ? "Stored-reference editing/save is disabled until a fresh authoritative status is published."
      : state.dirty
        ? "Unsaved edits — not persisted yet. Save desired reference to store them; " +
          "then use Activate reference to apply them while autonomous regulation is active."
        : "Validated edits persist the controller's stored reference; editing does not itself write inverter registers. " +
          "A saved change is pending until explicit Activate reference.")));
  for (const [key, input] of Object.entries(inputs)) {
    if (input.disabled) {
      input.title = key === "mode"
        ? "Unsupported here: Fixed Passive profile fixes mode 3"
        : "Unsupported here: Fixed Passive profile fixes timeout/action 0/0";
    }
  }
  const actions = el("div", {className: "ems-config-actions"});
  const save = el("button", {type: "submit", className: "ems-primary",
    title: staleControls
      ? "Disabled while authoritative status is stale/timeout; await fresh status"
      : "Persist stored reference values on Omarchy"},
    state.busy ? "Saving…" : "Save desired reference");
  save.disabled = state.busy || staleControls || legacyController;
  const reset = el("button", {type: "button", className: "ems-secondary",
    title: "Discard unsaved local edits"}, "Reset");
  reset.addEventListener("click", () => {
    state.dirty = false;
    state.editing = false;
    state.drafts = {};
    state.message = "";
    state.error = "";
    render();
  });
  actions.append(save, reset);
  form.append(actions);
  form.addEventListener("submit", event => {
    event.preventDefault();
    saveConfiguration(inputs);
  });
  container.append(form);
}

async function saveConfiguration(inputs) {
  if (state.busy) return;
  if (!hasActiveProfileContract(state.status?.controller)) {
    state.error = "Stored-reference editing requires a controller with the active-profile/pending-reference contract; coordinate controller deployment.";
    state.message = "";
    render();
    return;
  }
  if (controlsAreStale()) {
    state.error = "Authoritative status is stale; wait for a fresh status before saving the stored reference.";
    state.message = "";
    render();
    return;
  }
  const payload = {};
  const bounds = state.configuration?.configuration?.editable_bounds || DEFAULT_BOUNDS;
  for (const key of ["mode", "gdes_w", "blo_w", "bup_w", "timeout_s", "timeout_action"]) {
    const raw = String(inputs[key].value ?? "").trim();
    if (raw === "" || !/^[+-]?\d+$/.test(raw)) {
      state.error = `${inputs[key].name}: integer value required`;
      state.message = "";
      render();
      return;
    }
    const value = Number(raw);
    if (!Number.isInteger(value)) {
      state.error = `${inputs[key].name}: integer value required`;
      state.message = "";
      render();
      return;
    }
    if (bounds[key] && (value < Number(bounds[key].min) ||
        value > Number(bounds[key].max))) {
      state.error = `${inputs[key].name} must be within ` +
        `${bounds[key].min}..${bounds[key].max} ${bounds[key].unit || ""}`.trim();
      state.message = "";
      render();
      return;
    }
    payload[key] = value;
  }
  if (payload.blo_w > payload.bup_w) {
    state.error = "Blo must be <= Bup";
    state.message = "";
    render();
    return;
  }
  state.busy = true;
  state.error = "";
  state.message = "Saving and confirming configuration readback…";
  render();
  try {
    const result = await emsControllerSaveConfiguration(payload);
    if (!result?.readback?.verified) {
      throw new Error("Configuration readback verification failed");
    }
    state.configuration = {configuration: result.configuration};
    state.configurationSignature = null;
    state.needsConfiguration = true;
    state.dirty = false;
    state.editing = false;
    state.drafts = {};
    const comparison = result.configuration.comparison_status || "updated";
    state.message = `Stored reference saved and verified · ${fmtTime(result.readback.read_back_at)} · ` +
      `${comparison}` +
      (comparison === "differs" && state.status?.online
        ? " · pending Activate reference to apply to the inverter"
        : "");
    await refreshStatus();
  } catch (error) {
    state.error = `Configuration save failed: ${error.message}`;
    state.message = "";
  } finally {
    state.busy = false;
    render();
  }
}

function eventSummary(event) {
  const details = event?.details || {};
  const readable = details.message || details.summary || details.display_label;
  if (readable) return String(readable);
  return String(event?.event || "event").replaceAll("_", " ");
}

function renderEvents(host) {
  collapsible(host, "events",
    `Recent controller events (${state.events.length})`, body => {
      if (!state.events.length) {
        body.append(el("p", {className: "ems-hint"}, "No controller events available."));
        return;
      }
      const list = el("div", {className: "ems-events-list", role: "list"});
      for (const event of [...state.events].reverse().slice(0, 20)) {
        const row = el("div", {
          className: `ems-event-row severity-${String(event.severity || "info").toLowerCase()}`,
          role: "listitem",
        });
        row.append(el("span", {className: "ems-event-time"}, fmtTime(event.timestamp)));
        row.append(el("span", {className: "ems-event-code"},
          String(event.event || "event").replaceAll("_", " ")));
        row.append(el("span", {className: "ems-event-detail"}, eventSummary(event)));
        list.append(row);
      }
      body.append(list);
    });
}

function renderPanel() {
  const host = state.elements.body;
  if (!host) return;
  host.replaceChildren();
  const status = state.status || {};
  const controller = status.controller || null;
  const online = state.online === true && controller;
  const linkTimeout = Boolean(
    !online && controller && (status.transient_timeout || status.persistent_timeout));
  const publication = publicationFor(controller);
  const publicationStale = Boolean(online && controller && !publicationIsFresh(controller));
  const staleControls = Boolean(linkTimeout || publicationStale || state.reconciling);
  if (state.online === false && status.configured === false) {
    host.append(el("div", {className: "ems-banner warning"},
      "EMS Controller proxy is not configured for this Viewer."));
    return;
  }
  if (!online && !linkTimeout) {
    const backend = el("div", {className: "ems-banner danger"});
    backend.append(el("strong", {}, "EMS Controller offline"));
    backend.append(el("span", {}, ` · ${status.error?.message || status.error || "unreachable"}`));
    host.append(backend);
    if (state.error) host.append(el("p", {className: "ems-banner danger"}, state.error));
    if (state.events.length) renderEvents(host);
    return;
  }

  const configuration = state.configuration?.configuration || controller.configuration || {};
  const {desired, actual} = configValues();
  const differences = differenceFields();
  const overall = controller.overall_status || "unknown";
  const evidence = controller.evidence || {};
  const battery = evidence.battery || {};
  const protection = evidence.protection || {};
  const snapshot = controller.acquisition?.snapshot || {};
  const blockValues = Object.values(controller.evidence?.blocks || {});
  const freshCount = blockValues.filter(item => item?.usable).length;
  const stale = (controller.freshness?.stale_or_unusable_blocks) || [];

  // Primary controller identity, connection and distinct execution state.
  const executionInfo = executionStateInfo(controller);
  const execution = executionInfo.execution;
  const supervised = executionInfo.supervised;
  const rawActiveRegulation = executionInfo.state === "active_regulation";
  const activeRegulation = executionInfo.regulationConfirmed;
  const heroTone = linkTimeout
    ? (status.persistent_timeout ? "danger" : "warning")
    : (executionInfo.configured ? executionInfo.tone :
      (overall === "matches" ? "good" : overall === "differs" ? "warning" : "danger"));
  const hero = el("section", {className: `ems-hero ${heroTone}`});
  const heroTop = el("div", {className: "ems-hero-top"});
  heroTop.append(el("strong", {className: "ems-controller-name"},
    `${controller.service || "EMS controller"} ${controller.service_version || ""}`.trim()));
  heroTop.append(el("span", {className: "ems-connection-badge", id: "ems-connection-badge"},
    linkTimeout
      ? `${status.persistent_timeout ? "status unreachable" : "transient status timeout"} · last known ${fmtTime(status.last_success_at)} · ${status.endpoint?.address || "loopback"}:${status.endpoint?.port || "—"}`
      : `${status.service_status || "online"} · ${status.endpoint?.address || "loopback"}:${status.endpoint?.port || "—"}`));
  heroTop.append(el("span", {
    className: `ems-state-badge ${executionInfo.tone}`,
    id: "ems-execution-state",
    title: `Current status: ${executionInfo.state}` +
      (executionInfo.activeUnconfirmed
        ? ` · regulation_confirmed=${execution.regulation_confirmed === true}` +
          ` · optional readiness ${executionInfo.readinessBlockers.length
            ? executionInfo.readinessBlockers.join(", ")
            : "unavailable/mismatch"}`
        : "") +
      (executionInfo.historicalOnly
        ? ` · persisted historical state ${executionInfo.historicalState} (${executionInfo.historicalReason || "historical"})`
        : ""),
  }, `${executionInfo.label}${supervised ? " · supervised" : ""}${linkTimeout ? " · last known" : ""}`));
  heroTop.append(el("span", {
    className: `ems-state-badge ${overall === "matches" ? "good" : overall === "differs" ? "warning" : "danger"}`,
    title: "Stored reference comparison (separate from execution state)",
  }, overall.replaceAll("_", " ")));
  hero.append(heroTop);
  const currentReady = Boolean(execution.start_readiness?.ready);
  const executionSub = executionInfo.historicalOnly
    ? (currentReady
      ? "Ready · previous supervised attempt is historical (failed before physical transmission; no active restoration/unresolved write) · fresh preflight passed"
      : "Blocked · previous supervised attempt is historical · current preflight has blockers")
    : executionInfo.activeUnconfirmed
      ? `Active regulation NOT confirmed · optional readiness fail-closed${executionInfo.readinessBlockers.length
        ? ` · blockers: ${executionInfo.readinessBlockers.join(", ")}`
        : ""} · fresh live validation required`
    : executionInfo.regulationConfirmed
      ? (supervised
        ? "Supervised commissioning active · operator supervision required · single bounded attempt · manual Stop & Restore required"
        : "Autonomous Fixed Passive active · change-only writes · fresh readback verified")
      : executionInfo.state === "paused"
        ? "Paused · automatic regulation suspended · settings unchanged"
        : executionInfo.state === "manual_ownership"
          ? "Manual ownership · autonomous writes stopped · restoration obligation preserved"
          : executionInfo.currentStatus?.tone === "danger" ||
              execution.recovery_required
            ? (supervised
              ? "Supervised commissioning blocked/stopped · no automatic retry/reactivation · manual operator action required"
              : "Recovery required · autonomous writes stopped")
            : executionInfo.configured
              ? (supervised
                ? "Supervised commissioning configured · one bounded Start EMS attempt · direct operator supervision required"
                : "Autonomous execution configured; not actively regulating")
              : "Monitoring only · autonomous execution not commissioned/enabled";
  hero.append(el("div", {className: "ems-hero-sub"},
    `${executionSub} · ${execution.physical_write_capability ? "write path configured" : "no inverter write capability"}`));
  host.append(hero);
  if (linkTimeout) {
    const banner = el("div", {
      className: `ems-banner ${status.persistent_timeout ? "danger" : "warning"}`,
      id: status.persistent_timeout
        ? "ems-controller-persistent-timeout" : "ems-controller-transient-timeout",
    });
    banner.append(el("strong", {},
      status.persistent_timeout
        ? "Controller status unreachable (persistent timeout)"
        : "Transient Viewer status timeout"));
    banner.append(el("span", {},
      ` · showing last known controller state from ${fmtTime(status.last_success_at)} · ${status.error?.message || "request timed out"} · status-link timeout only; mutating controls disabled · inverter and shared acquisition continue independently · emergency Stop & Restore remains available with live controller validation.`));
    host.append(banner);
  } else if (publicationStale) {
    const banner = el("div", {
      className: "ems-banner warning",
      id: "ems-controller-stale-publication",
    });
    banner.append(el("strong", {}, "Authoritative status publication stale"));
    banner.append(el("span", {},
      ` · last evaluated ${fmtTime(publication?.evaluated_at)} · age ${fmtValue(publication?.age_s, "s")} / max ${fmtValue(publication?.max_age_s, "s")} · mutating controls disabled · emergency Stop & Restore remains available with live controller validation.`));
    host.append(banner);
  }

  // Primary lifecycle actions; all fail closed when commissioning gates or
  // authorization are unresolved.  Manual Control still opens the existing
  // Inverter Control workspace after coordinated ownership handover.  Stale
  // status disables all mutating controls except the emergency Stop & Restore
  // path, which is revalidated live by the controller.
  const actions = el("div", {className: "ems-actions", id: "ems-controller-actions"});
  const actionButton = (action, label, id, {primary = false, danger = false,
    title = "", confirmText = "", openManual = false, payload = {},
    emergency = false} = {}) => {
    const availability = actionAvailability(execution, action);
    const staleBlocked = staleControls && !emergency;
    const availableForClick = availability.available && !staleBlocked;
    let resolvedTitle = availability.available ? (title || label) : availability.reason;
    if (staleBlocked) {
      resolvedTitle = `Disabled while authoritative status is stale/timeout; wait for fresh status before using ${label}`;
    } else if (emergency && staleControls && availability.available) {
      resolvedTitle = `${title || label} · emergency path: live controller revalidates authorization and restoration snapshot; displayed status is stale`;
    }
    const button = el("button", {
      type: "button",
      className: `${primary ? "ems-primary" : "ems-secondary"}${danger ? " ems-danger" : ""}`,
      id,
      title: resolvedTitle,
      disabled: !availableForClick || state.actionBusy ? "disabled" : undefined,
      "aria-disabled": String(!availableForClick || state.actionBusy),
    }, state.actionBusy ? `${label}…` : label);
    button.addEventListener("click", () => {
      runExecutionAction(action, label, {
        confirmText, openManual, payload,
      }).catch(console.error);
    });
    return button;
  };
  const manualAvailability = actionAvailability(execution, "manual-control");
  const manualDisabled = staleControls || state.actionBusy;
  const manual = el("button", {
    type: "button", className: "ems-primary", id: "ems-manual-control-open",
    title: staleControls
      ? "Disabled while authoritative status is stale/timeout; emergency Stop & Restore remains available"
      : (manualAvailability.available
        ? "Stop autonomous writes, release ownership and open manual Inverter Control"
        : (execution.configured ? manualAvailability.reason :
          "Open manual Inverter Control (shared acquisition handover coordinated)")),
    disabled: manualDisabled ? "disabled" : undefined,
    "aria-disabled": String(manualDisabled),
  }, "Manual Control");
  manual.addEventListener("click", () => {
    if (staleControls || state.actionBusy) return;
    if (execution.configured && manualAvailability.available) {
      runExecutionAction("manual-control", "Manual Control", {
        openManual: true,
      }).catch(console.error);
    } else {
      openManualControlPanel();
    }
  });
  const transfer = el("button", {type: "button", className: "ems-secondary",
    id: "ems-transfer-to-ems",
    title: staleControls
      ? "Disabled while authoritative status is stale/timeout"
      : "Open verified manual settings transfer to EMS stored reference",
    disabled: staleControls || state.actionBusy ? "disabled" : undefined,
    "aria-disabled": String(staleControls || state.actionBusy)});
  transfer.textContent = "Transfer to EMS";
  transfer.addEventListener("click", () => {
    if (staleControls || state.actionBusy) return;
    const panel = document.getElementById("inverter-control-panel");
    if (panel?.hidden) document.getElementById("control-open")?.click();
    window.dispatchEvent(new CustomEvent("ari:ems-transfer-open"));
  });
  if (!rawActiveRegulation) {
    actions.append(
      actionButton("start", supervised ? "Start Supervised EMS" : "Start EMS",
        "ems-start-ems", {
          primary: true,
          title: supervised
            ? "Start one bounded supervised Fixed Passive commissioning attempt with fresh preflight, readback verification and continuous battery/protection monitoring"
            : (execution.active_profile
              ? "Return to the last active Fixed Passive profile with fresh preflight; pending stored reference changes require Activate reference"
              : "Load stored Fixed Passive profile, capture original obligation and start"),
          confirmText: supervised
            ? "Start supervised EMS commissioning? Consumes the single bounded attempt, writes only Fixed Passive 0/100/400 differences after fresh preflight/readback, monitors battery/protection continuously, and requires manual Stop & Restore. No retry or unattended reactivation."
            : "Start autonomous Fixed Passive EMS? Exclusive ownership is acquired and only differing settings are written.",
        }),
      actionButton("transfer-activate", "Transfer & Activate", "ems-transfer-activate", {
        primary: true,
        title: "Transfer verified manual settings/ownership without intermediate restoration",
        confirmText: "Transfer verified manual settings and ownership to EMS now?",
      }));
  }
  actions.append(
    actionButton("pause", "Pause EMS", "ems-pause-ems", {
      title: "Suspend automatic regulation without changing inverter settings",
    }),
    manual,
    actionButton("stop-restore", "Stop & Restore", "ems-stop-restore", {
      danger: true,
      emergency: true,
      title: "Restore captured original settings in order and stop EMS",
      confirmText: staleControls
        ? "EMERGENCY Stop & Restore: displayed status is stale, and the controller will revalidate authorization, ownership and the captured restoration snapshot live. Restore original settings and stop EMS now?"
        : "Stop EMS and restore the captured original configuration?",
    }),
    actionButton("reconcile", "Reconcile", "ems-reconcile", {
      title: "Read-only reconciliation of an unresolved physical write",
      confirmText: "Reconcile the unresolved write with a fresh read-only read? No write is sent.",
      payload: {confirm: true},
    }),
    transfer,
  );
  host.append(actions);
  const ownershipInfo = ownershipSummary(controller);
  host.append(el("div", {
    className: "ems-compact-line",
    id: "ems-ownership-summary",
  }, ownershipInfo.text));
  const executionAuth = execution.authorization || {};
  host.append(el("div", {
    className: "ems-compact-line",
    id: "ems-execution-budget",
  }, `Execution permissions: writes ${fmtValue(execution.write_count_boot)}/` +
    `${fmtValue(execution.max_writes_per_boot)} · normal headroom ` +
    `${fmtValue(execution.normal_write_headroom)} · restore reserve ` +
    `${fmtValue(execution.restoration_write_reserve)} · restoration obligation ` +
    `${execution.restoration_required ? "required" : "none"} · auth ` +
    `${executionAuth.valid ? "valid" : "invalid"}` +
    (executionAuth.max_commands !== undefined && executionAuth.max_commands !== null
      ? ` (${executionAuth.max_commands} commands)` : "") +
    (executionAuth.expires_at
      ? ` · expires ${fmtTime(executionAuth.expires_at)}` : "")));
  const previousAttempt = executionInfo.previousAttempt;
  if (previousAttempt && (previousAttempt.attempt_id || previousAttempt.state)) {
    host.append(el("p", {
      className: `ems-compact-line${executionInfo.historicalOnly ? "" : " ems-inline-warning"}`,
      id: "ems-previous-attempt",
    }, `${executionInfo.historicalOnly ? "Previous failed attempt (historical)" : "Supervised attempt"}: ` +
      `${previousAttempt.state || previousAttempt.error_category || "unknown"} · ` +
      `authorization ${previousAttempt.authorization_id || "—"} · ` +
      `consumed ${previousAttempt.consumed ? "yes" : "no"} · ` +
      `physical transmission ${previousAttempt.physical_transmission ? "yes" : "no"}` +
      (executionInfo.historicalOnly
        ? ` · current readiness ${currentReady ? "ready" : "blocked"}` : "")));
  }
  if (!executionInfo.configured && executionInfo.enabled) {
    const blocker = (execution.authorization?.commissioning_blockers || []);
    host.append(el("p", {className: "ems-inline-warning", id: "ems-execution-blocker"},
      `Execution locked · ${blocker.length
        ? `commissioning requirements unresolved (${blocker.length})`
        : (execution.authorization?.message || execution.authorization?.category ||
           "authorization required")}`));
  }
  if (execution.unresolved_write) {
    host.append(el("p", {className: "ems-inline-warning", id: "ems-unresolved-write"},
      "Unresolved physical write present — no automatic retry; read-only reconciliation/recovery required."));
  }
  const startReadiness = execution.start_readiness || {};
  const currentBlockers = Array.isArray(startReadiness.blockers)
    ? startReadiness.blockers
    : (Array.isArray(execution.actions?.start?.blockers)
      ? execution.actions.start.blockers : []);
  if (executionInfo.activeUnconfirmed) {
    const readinessBox = el("div", {
      className: "ems-inline-warning", id: "ems-regulation-unconfirmed",
    });
    readinessBox.append(el("strong", {},
      "Active regulation NOT confirmed — optional operation readiness fail-closed"));
    readinessBox.textContent += " · " + (executionInfo.readinessBlockers.length
      ? `blockers: ${executionInfo.readinessBlockers.join(", ")}`
      : "optional_operation_readiness unavailable or inconsistent");
    readinessBox.title =
      "Persisted active_regulation is not sufficient; regulation_confirmed and fresh ems_optional_operation_readiness_v1 are required for confirmed active status.";
    host.append(readinessBox);
  }
  if (execution.enabled && !rawActiveRegulation && currentBlockers.length) {
    const blockerBox = el("div", {
      className: "ems-inline-warning", id: "ems-start-blockers",
    });
    blockerBox.append(el("strong", {},
      `Start blocked — all current blockers (${currentBlockers.length})`));
    const blockerList = el("ul", {className: "ems-blocker-list"});
    currentBlockers.forEach(blocker => blockerList.append(
      el("li", {}, String(blocker))));
    blockerBox.append(blockerList);
    host.append(blockerBox);
  }

  // Visible protection warnings are never hidden in collapsible sections.
  const protectionActive = Boolean(protection.bms_protection_nonzero);
  const alarmsActive = Boolean(protection.bms_alarms_nonzero);
  const lowTemperature = protection.bms_low_temperature_charging || {};
  const lowTemperatureFlag = Boolean(lowTemperature.flag_set);
  const lowTemperatureMessage = lowTemperature.operator_message ||
    "Battery low-temperature charging indication";
  const firmware = protection.bms_firmware || lowTemperature.firmware || {};
  const thresholds = firmware.thresholds || lowTemperature.thresholds || {};
  const readinessEligibility = execution.start_readiness?.charging_eligibility;
  const eligibility = (
    readinessEligibility?.contract === "bms_charging_eligibility_v1"
      ? readinessEligibility
      : (execution.bms_charging_eligibility?.contract === "bms_charging_eligibility_v1"
        ? execution.bms_charging_eligibility
        : (protection.bms_charging_eligibility || {})));
  const eligibilityKnown =
    eligibility.contract === "bms_charging_eligibility_v1" &&
    typeof eligibility.eligible === "boolean";
  const eligibilityBlocked = eligibility.status === "blocked" ||
    eligibility.eligible === false;
  const eligibilityEligible = eligibility.eligible === true;
  const unknownAlarmBits = Number(eligibility.alarm_unknown_bits || 0);
  const lowTemperatureOnly = Boolean(
    lowTemperatureFlag && eligibility.low_temperature_indication_only &&
    eligibilityEligible);
  const firmwareThresholdText = thresholds.activation_threshold_c !== undefined
    ? `${firmware.firmware || "BMS"} defaults: indication activation ≤${thresholds.activation_threshold_c} °C, hysteresis release >${thresholds.release_threshold_c} °C (not a charging-permission threshold or runtime configuration)`
    : "BMS firmware profile unresolved; firmware-default indication thresholds unavailable";
  const minimumCellTemperature = eligibility.minimum_cell_temperature_c ??
    protection.bms_cell_temperature_c;
  const dynamicChargeLimit = eligibility.dynamic_charge_current_limit_a ??
    protection.battery_charge_current_limit_a;
  const proposedChargeCurrent = eligibility.approximate_charge_current_a;
  const eligibilityBlockers = Array.isArray(eligibility.blockers)
    ? eligibility.blockers : [];
  const protectionLine = el("div", {
    className: `ems-protection-line ${protectionActive || (eligibilityBlocked && alarmsActive) ? "danger" : alarmsActive || eligibilityBlocked ? "warning" : "good"}`,
    id: "ems-protection-warning",
  });
  let protectionParts;
  if (protectionActive) {
    protectionParts = [
      `Protection: BMS protection bits set (${protection.bms_protection_0_raw ?? "—"} / ${protection.bms_protection_1_raw ?? "—"})`,
      ...eligibilityBlockers,
    ];
  } else if (lowTemperatureOnly) {
    protectionParts = [
      `BMS indication: ${lowTemperatureMessage} (bit 12/28)${firmware.firmware ? ` · ${firmware.firmware}` : ""}`,
      "not a confirmed charging prohibition",
      `supervised eligible · min cell ${fmtValue(minimumCellTemperature, "°C")} · limit ${fmtValue(dynamicChargeLimit, "A")}` +
        (proposedChargeCurrent !== null && proposedChargeCurrent !== undefined
          ? ` · ≈${fmtValue(proposedChargeCurrent, "A")} proposed` : ""),
      firmwareThresholdText,
    ];
  } else if (alarmsActive || eligibilityBlocked) {
    protectionParts = [
      eligibilityBlocked
        ? "BMS charging eligibility blocked"
        : `Protection: BMS alarm bits set (${fmtValue(protection.bms_alarms_raw)})`,
      ...(eligibilityBlocked && alarmsActive
        ? [`alarm bits set (${fmtValue(protection.bms_alarms_raw)})`] : []),
      unknownAlarmBits
        ? `unknown alarm bits 0x${unknownAlarmBits.toString(16)}`
        : (lowTemperatureFlag
          ? (eligibilityKnown
            ? "low-temperature indication present (not itself a confirmed charging prohibition)"
            : "low-temperature indication; charging eligibility not evaluated")
          : "other alarm/eligibility bits present"),
      ...(eligibilityBlockers.length
        ? [`blockers: ${eligibilityBlockers.join(", ")}`]
        : ["other bit meanings unresolved — not treated as confirmed fault, harmless or alarm-free"]),
      firmwareThresholdText,
    ];
  } else {
    protectionParts = [
      `Protection: BMS protection ${protection.bms_protection_0_raw ?? "—"}/${protection.bms_protection_1_raw ?? "—"}`,
      `alarms ${fmtValue(protection.bms_alarms_raw)} (bit 12/28 clear; other bits unresolved)`,
      `limits ${fmtValue(protection.battery_charge_current_limit_a, "A")} / ${fmtValue(protection.battery_discharge_current_limit_a, "A")}`,
    ];
    if (eligibilityEligible) {
      protectionParts.push(`charging eligible · min cell ${fmtValue(minimumCellTemperature, "°C")}`);
    }
  }
  protectionLine.textContent = protectionParts.join(" · ");
  protectionLine.title = `${lowTemperatureMessage} · ${firmwareThresholdText} · other alarm bit meanings unresolved; zero is not alarm-free`;
  host.append(protectionLine);

  // Single-line battery summary with dynamic limits and measured-voltage
  // equivalent power kept clearly distinct from BMS permission.
  const chargeEquivalent = protection.battery_charge_equivalent_power?.raw_product_w;
  const dischargeEquivalent = protection.battery_discharge_equivalent_power?.raw_product_w;
  const batteryLine = el("div", {className: "ems-compact-line ems-battery-line", id: "ems-battery-summary"});
  batteryLine.textContent =
    `Battery ${fmtValue(battery.power_w, "W")} · SOC ${fmtValue(battery.soc_pct, "%")} · ` +
    `${fmtValue(battery.temperature_c, "°C")} · ${fmtValue(battery.voltage_v, "V")} · ` +
    `${fmtValue(battery.current_a, "A")} · SOH ${fmtValue(battery.soh_pct, "%")} · ` +
    `Limits ${fmtValue(protection.battery_charge_current_limit_a, "A")}/` +
    `${fmtValue(protection.battery_discharge_current_limit_a, "A")}` +
    (chargeEquivalent !== null && chargeEquivalent !== undefined
      ? ` · ≈${fmtValue(Math.round(Number(chargeEquivalent)), "W")}/${fmtValue(Math.round(Number(dischargeEquivalent)), "W")} @${fmtValue(battery.voltage_v, "V")}`
      : " · equivalent power unavailable without measured voltage");
  batteryLine.title =
    "Dynamic current limits and measured-voltage equivalent power are display candidates only; not a BMS permission or control-usable value.";
  host.append(batteryLine);

  // Compact acquisition health line.
  const acquisitionLine = el("div", {className: "ems-compact-line", id: "ems-acquisition-health"});
  const ownershipMode = snapshot.paused_for_ownership ? "yielded/paused" :
    snapshot.ownership?.lease?.mode || "—";
  acquisitionLine.textContent =
    `Acquisition: ${controller.acquisition?.source === "snapshot" ? "shared snapshot" : "direct gateway"} · ` +
    `${snapshot.communication_outcome || "—"} · blocks ${freshCount}/${blockValues.length} · ` +
    `seq ${fmtValue(snapshot.sequence ?? controller.acquisition?.source)} · local lease ${ownershipMode}`;
  host.append(acquisitionLine);
  if (stale.length) {
    host.append(el("p", {className: "ems-inline-warning"},
      `Stale/unusable blocks: ${stale.join(", ")}`));
  }
  if ((controller.blockers || []).length) {
    host.append(el("p", {className: "ems-inline-warning"},
      `Evidence warnings: ${controller.blockers.join(", ")}`));
  }
  if (controller.communication?.last_error_message) {
    host.append(el("p", {className: "ems-inline-warning"},
      `Communication: ${controller.communication.last_error_message}`));
  }

  // Compact stored vs actual settings.
  const settings = el("section", {className: "ems-section ems-settings"});
  settings.append(el("div", {className: "ems-section-title"}, "Stored vs actual"));
  const header = el("div", {className: "ems-value-row ems-value-head"});
  header.append(el("span", {}, "Setting"), el("strong", {}, "Stored"),
    el("strong", {}, "Actual"), el("span", {}, "Status"));
  settings.append(header);
  settings.append(valueRow("Mode", modeLabel(desired.mode),
    modeLabel(actual.mode, actual.mode_label), "", differences.has("mode"), "mode"));
  settings.append(valueRow("Gdes", desired.gdes_w, actual.gdes_w, "W",
    differences.has("gdes_w"), "gdes_w"));
  settings.append(valueRow("Blo", desired.blo_w, actual.blo_w, "W",
    differences.has("blo_w"), "blo_w"));
  settings.append(valueRow("Bup", desired.bup_w, actual.bup_w, "W",
    differences.has("bup_w"), "bup_w"));
  settings.append(valueRow("Timeout / action",
    `${desired.timeout_s ?? "—"} s / ${desired.timeout_action ?? "—"}`,
    `${actual.timeout_s ?? "—"} s / ${actual.timeout_action ?? "—"}`, "",
    differences.has("timeout_s") || differences.has("timeout_action"), "timeout_s"));
  if ((controller.configuration?.differences || []).length) {
    settings.append(el("p", {className: "ems-inline-warning"},
      "Stored reference differs: " +
      controller.configuration.differences.map(
        d => `${d.field} ${d.actual} → ${d.desired}`).join(", ")));
  }
  const activeProfile = execution.active_profile || null;
  const referenceFields = [
    "mode", "gdes_w", "blo_w", "bup_w", "timeout_s", "timeout_action",
  ];
  const pendingReferenceFields = Array.isArray(
    execution.pending_reference_change_fields)
    ? execution.pending_reference_change_fields
    : activeProfile
      ? referenceFields.filter(key => activeProfile[key] !== desired[key])
      : [];
  const pendingReference = Boolean(execution.pending_reference_change) ||
    pendingReferenceFields.length > 0;
  if (activeProfile || pendingReference) {
    const referenceText = pendingReference
      ? `Pending reference change: stored desired differs from active applied ` +
        `profile (${pendingReferenceFields.join(", ") || "values"}). ` +
        `Activate reference applies it through fresh preflight, write budget ` +
        `and restoration reserve.`
      : "Active applied reference matches the stored desired reference.";
    settings.append(el("p", {
      className: pendingReference
        ? "ems-inline-warning" : "ems-compact-line",
      id: "ems-reference-status",
    }, referenceText));
    if (pendingReference) {
      const availability = actionAvailability(execution, "activate-reference");
      const activate = el("button", {
        type: "button", className: "ems-primary", id: "ems-activate-reference",
        title: availability.available
          ? "Explicitly activate the stored desired reference while autonomous regulation is active; fresh preflight, change-only write and restoration reserve remain enforced"
          : availability.reason,
        disabled: (!availability.available || staleControls || state.actionBusy)
          ? "disabled" : undefined,
        "aria-disabled": String(!availability.available ||
          staleControls || state.actionBusy),
      }, state.actionBusy ? "Activating…" : "Activate reference");
      activate.addEventListener("click", () => {
        const target = desired;
        runExecutionAction("activate-reference", "Activate reference", {
          payload: {expected_desired: {...target}},
          confirmText: `Activate stored reference (Mode ${target.mode}, ` +
            `Gdes ${target.gdes_w} W, Blo ${target.blo_w} W, Bup ` +
            `${target.bup_w} W)? The controller runs fresh preflight and ` +
            `change-only writes while preserving the restoration obligation ` +
            `and reserve.`,
        }).catch(console.error);
      });
      settings.append(activate);
    }
  }
  host.append(settings);

  if (state.error) host.append(el("p", {className: "ems-banner danger"}, state.error));
  if (state.message) host.append(el("p", {className: "ems-banner good"}, state.message));

  // Collapsible details keep the default 960px view compact.
  collapsible(host, "acquisition", "Local acquisition details", body => {
    const grid = el("div", {className: "ems-mini-grid"});
    const item = (label, value) => {
      const card = el("div", {className: "ems-status-card"});
      card.append(el("span", {className: "ems-card-label"}, label));
      card.append(el("strong", {}, value));
      grid.append(card);
    };
    item("Sequence", fmtValue(snapshot.sequence ?? controller.acquisition?.source));
    item("Outcome", snapshot.communication_outcome || "—");
    item("Fresh blocks", `${freshCount}/${blockValues.length}`);
    item("Last cycle", fmtTime(snapshot.cycle_completed_at));
    item("Source", controller.acquisition?.source === "snapshot" ? "shared snapshot" : "direct gateway");
    item("Ownership", ownershipMode);
    body.append(grid);
    if (stale.length) {
      body.append(el("p", {className: "ems-inline-warning"},
        `Stale/unusable blocks: ${stale.join(", ")}`));
    }
  });

  collapsible(host, "technical", "Technical, communication & rollback", body => {
    const comm = controller.communication || {};
    const lines = [
      `Last successful verification: ${fmtTime(controller.controller?.last_success_at ?? comm.last_success_at)}`,
      `Communication: ${comm.state || "unknown"} · failures ${comm.consecutive_failures ?? 0} · backoff ${comm.backoff_s ?? "—"} s`,
      `Controller poll interval: ${controller.controller?.poll_interval_s ?? "—"} s · restarts ${controller.controller?.restart_count ?? 0}`,
      `Stored reference source: ${configuration.storage?.source || "config default"}` +
        (configuration.storage?.updated_at ? ` · persisted ${fmtTime(configuration.storage.updated_at)}` : ""),
      `Rollback profile: ${configuration.rollback_available && configuration.previous_profile?.desired
        ? `available (mode ${configuration.previous_profile.desired.mode}, ` +
          `Gdes ${configuration.previous_profile.desired.gdes_w} W, ` +
          `Blo ${configuration.previous_profile.desired.blo_w} W, ` +
          `Bup ${configuration.previous_profile.desired.bup_w} W)`
        : "none recorded"}`,
      `Execution mode: ${execution.execution_mode || "permanent_autonomous"} · ` +
        `supervised ${execution.supervised_commissioning ? "yes" : "no"} · ` +
        `single attempt consumed ${execution.single_activation_attempt_consumed ? "yes" : "no"}`,
      `Execution: ${executionInfo.label}${executionInfo.historicalOnly
        ? ` (persisted historical state ${executionInfo.historicalState}: ${executionInfo.historicalReason || "historical"})`
        : ""} · restoration obligation ${execution.restoration_required ? "preserved" : "none"} · ` +
        `writes this boot ${execution.write_count_boot ?? 0}/${execution.max_writes_per_boot ?? "—"}` +
        ` · normal headroom ${execution.normal_write_headroom ?? "—"}` +
        ` · restore reserve ${execution.restoration_write_reserve ?? "—"}`,
      `Active applied reference: ${activeProfile
        ? `Mode ${activeProfile.mode} / Gdes ${activeProfile.gdes_w} W / Blo ${activeProfile.blo_w} W / Bup ${activeProfile.bup_w} W`
        : "unavailable (not active or legacy controller)"} · pending reference ` +
        `${pendingReference ? `yes (${pendingReferenceFields.join(", ")})` : "no"}`,
      `Restart recovery writes (persisted): ${execution.restart_recovery_writes ?? 0}` +
        (execution.restart_recovery_writes_note
          ? ` · ${execution.restart_recovery_writes_note}` : ""),
      `Autonomous control ownership: ${execution.ownership?.held
        ? `held · mode ${execution.ownership?.mode || "—"} · owner ${execution.ownership?.owner_id || "—"} · gateway lease ${execution.ownership?.gateway_lease?.lease_id || "—"}`
        : "released/not held"} · manual control ${ownershipInfo.mode === "manual" ? "active" : "inactive"}`,
      `Status publication: ${publication?.source || "—"} · evaluated ${fmtTime(publication?.evaluated_at)} · age ${fmtValue(publication?.age_s, "s")} / max ${fmtValue(publication?.max_age_s, "s")} · ${publication?.fresh === true ? "fresh" : "stale"}${publication?.stale_reason ? ` (${publication.stale_reason})` : ""}`,
      `Local acquisition lease: ${snapshot.ownership?.lease?.mode || "—"} · owner ${snapshot.ownership?.lease?.owner_id || "—"} · read-only acquisition ${snapshot.ownership?.local_acquisition_allowed === false ? "paused" : "continues"} · manual pause ${snapshot.ownership?.local_acquisition_paused_for_manual ? "yes" : "no"}`,
      ...(rawActiveRegulation || activeRegulation
        ? [`Start restrictions during active regulation (expected): ${
            (execution.actions?.start?.blockers?.length
              ? execution.actions.start.blockers
              : [execution.actions?.start?.reason || "already_active"]).join(", ")}`]
        : currentBlockers.length
          ? [`Current start blockers: ${currentBlockers.join(", ")}`] : []),
      `Current charging eligibility (${execution.bms_charging_eligibility_scope || "current"}): ` +
        `${execution.bms_charging_eligibility?.status ?? "—"} · ` +
        `min cell ${execution.bms_charging_eligibility?.minimum_cell_temperature_c ?? "—"} °C · ` +
        `limit ${execution.bms_charging_eligibility?.dynamic_charge_current_limit_a ?? "—"} A`,
      ...(startReadiness.firmware_unsupported_fault_words?.length
        ? [`Firmware-unsupported fault words (capability mask; not required and not treated as zero): ${startReadiness.firmware_unsupported_fault_words.join(", ")}`]
        : []),
      `Captured original restoration snapshot: ${execution.original_snapshot?.present
        ? `${execution.original_snapshot.digest?.slice(0, 12) || "present"} (${execution.original_snapshot.source || "captured"})`
        : "not captured"}`,
      ...(execution.last_preflight_blockers?.length
        ? [`${executionInfo.historicalOnly ? "Previous attempt blockers (historical)" : "Execution blockers"}: ${execution.last_preflight_blockers.join(", ")}`] : []),
      ...(execution.supervised_monitor?.last_checked_at
        ? [`${execution.supervised_monitor_scope === "historical_previous_attempt" ? "Previous attempt monitor (historical)" : "Supervised monitor"}: ${execution.supervised_monitor.checks ?? 0} check(s) · ` +
           `${execution.supervised_monitor.battery_temperature_c ?? "—"} °C · ` +
           `SOC ${execution.supervised_monitor.battery_soc_pct ?? "—"} % · ` +
           `protection ${execution.supervised_monitor.bms_protection_0_raw ?? "—"}/` +
           `${execution.supervised_monitor.bms_protection_1_raw ?? "—"} · ` +
           `alarms ${execution.supervised_monitor.bms_alarms_raw ?? "—"} · ` +
           `cell ${execution.supervised_monitor.bms_cell_temperature_c ?? "—"} °C · ` +
           `firmware ${execution.supervised_monitor.bms_firmware ?? "—"} · ` +
           `charging ${execution.supervised_monitor.charging_eligibility?.status ?? "—"}`] : []),
      `Watchdog/failure policy: ${execution.passive_watchdog_behavior || "timeout 0/0 disabled"}`,
      ...(execution.commissioning_requirements_remaining || []).map(item => `Commissioning: ${item}`),
      ...(execution.supervised_commissioning_requirements || []).map(item => `Supervised commissioning: ${item}`),
      ...(execution.permanent_unattended_requirements_remaining || []).map(item => `Permanent unattended: ${item}`),
    ];
    for (const line of lines) body.append(el("p", {className: "ems-hint"}, line));
  });

  const legacyController = !hasActiveProfileContract(controller);
  if (legacyController) {
    host.append(el("p", {
      className: "ems-inline-warning",
      id: "ems-legacy-compatibility-warning",
    }, "Controller does not advertise active-profile/pending-reference semantics. Stored-reference editing is disabled; coordinate compatible controller deployment before changing the stored reference."));
  }
  collapsible(host, "editor", "Edit stored reference", body => {
    renderEditor(body, {staleControls, legacyController});
  });

  renderEvents(host);
}

function panelStatusSignature() {
  const status = state.status || {};
  const controller = status.controller || {};
  const execution = controller.execution || {};
  const publication = publicationFor(controller) || {};
  return JSON.stringify({
    online: state.online,
    error: state.error,
    transient: status.transient_timeout,
    persistent: status.persistent_timeout,
    overall: controller.overall_status,
    state: execution.state,
    confirmed: execution.regulation_confirmed,
    actions: execution.actions,
    ownership: execution.ownership,
    blockers: execution.optional_operation_readiness?.blockers,
    events: (state.events || []).slice(0, 5).map(event =>
      event.sequence ?? event.event_id ?? event.type ?? ""),
    fresh: publicationIsFresh(controller),
    reconciling: state.reconciling,
  });
}

async function refreshStatus({signal = undefined, force = false} = {}) {
  if (state.statusInFlight && !force) return false;
  if (force && state.statusController) state.statusController.abort();
  const seq = ++state.statusSeq;
  const controller = signal ? null : new AbortController();
  const activeSignal = signal || controller.signal;
  if (controller) state.statusController = controller;
  state.statusInFlight = true;
  let succeeded = false;
  try {
    const result = await emsControllerStatus(activeSignal, 50);
    if (seq !== state.statusSeq || activeSignal.aborted) return false;
    state.status = result;
    state.online = Boolean(result.online);
    state.events = result.events || [];
    const linkTimeout = Boolean(result.transient_timeout || result.persistent_timeout);
    const controllerPayload = result.controller || {};
    const configSignature = JSON.stringify(controllerPayload.configuration || {});
    const needConfiguration = Boolean(
      result.online && !state.dirty && state.open &&
      (state.needsConfiguration || !state.configuration ||
       configSignature !== state.configurationSignature));
    if (needConfiguration) {
      try {
        const config = await emsControllerConfiguration(activeSignal);
        if (seq !== state.statusSeq || activeSignal.aborted) return false;
        if (config.online && config.configuration) {
          state.configuration = {configuration: config.configuration};
          state.configurationSignature = configSignature;
          state.needsConfiguration = false;
        }
      } catch (error) {
        if (error?.name === "AbortError") return false;
        // Status remains usable; configuration read errors are shown below.
      }
    }
    state.error = result.error?.message && !linkTimeout
      ? `${result.error.category || "error"}: ${result.error.message}`
      : (state.error && state.online ? "" : (linkTimeout ? "" : state.error));
    if (result.online && !state.error) state.error = "";
    state.reconciling = false;
    succeeded = true;
  } catch (error) {
    if (error?.name === "AbortError" || seq !== state.statusSeq) return false;
    state.online = false;
    state.status = {configured: true, online: false,
      error: {category: "viewer_proxy_error", message: error.message}};
    state.error = `Viewer proxy error: ${error.message}`;
  } finally {
    if (state.statusController === controller) state.statusController = null;
    if (seq === state.statusSeq) state.statusInFlight = false;
  }
  state.loaded = true;
  renderSummary();
  if (state.open) {
    const signature = panelStatusSignature();
    if (!state.dirty || signature !== state.panelStatusSignature) {
      const active = document.activeElement;
      const activeName = active?.getAttribute?.("name") || null;
      const selectionStart = typeof active?.selectionStart === "number"
        ? active.selectionStart : null;
      const selectionEnd = typeof active?.selectionEnd === "number"
        ? active.selectionEnd : null;
      state.panelStatusSignature = signature;
      renderPanel();
      if (activeName) {
        const replacement = state.elements.body?.querySelector(
          `input[name="${activeName}"]`);
        if (replacement) {
          replacement.focus();
          if (selectionStart !== null && typeof replacement.setSelectionRange === "function") {
            try { replacement.setSelectionRange(selectionStart, selectionEnd); }
            catch (_error) { /* input type may not support selection */ }
          }
        }
      }
    }
  }
  return succeeded;
}

function render() {
  renderSummary();
  if (state.open) renderPanel();
}

function ensureRefreshScheduler() {
  if (refreshScheduler) return refreshScheduler;
  refreshScheduler = createRefreshScheduler({
    intervalMs: REFRESH_MS,
    refresh: ({signal}) => refreshStatus({signal}),
    shouldRun: () => state.open && !state.busy && !state.actionBusy,
    onVisibleStart: () => {
      state.reconciling = true;
      renderSummary();
      if (state.open) renderPanel();
    },
  });
  return refreshScheduler;
}

export function setupEmsController() {
  const openButton = document.getElementById("ems-controller-open");
  const panel = document.getElementById("ems-controller-panel");
  const closeButton = document.getElementById("ems-controller-close");
  const body = document.getElementById("ems-controller-body");
  if (!openButton || !panel || !body) return;
  state.elements = {openButton, panel, body};
  openButton.addEventListener("click", () => {
    state.open = !state.open;
    panel.hidden = !state.open;
    openButton.setAttribute("aria-expanded", String(state.open));
    if (state.open) {
      if (!state.loaded) render();
      state.needsConfiguration = true;
      const scheduler = ensureRefreshScheduler();
      scheduler.start();
      scheduler.trigger({force: true}).catch(() => {});
    } else {
      refreshScheduler?.stop();
    }
  });
  closeButton?.addEventListener("click", () => {
    state.open = false;
    panel.hidden = true;
    openButton.setAttribute("aria-expanded", "false");
    refreshScheduler?.stop();
  });
  window.addEventListener("ari:ems-controller-updated", () => {
    if (state.open) {
      const scheduler = ensureRefreshScheduler();
      scheduler.start();
      scheduler.trigger({force: true}).catch(() => {});
    }
  });
  render();
  // One bounded status fetch populates the header summary without changing
  // device acquisition or starting any polling while the panel is closed.
  refreshStatus().catch(() => {});
}
