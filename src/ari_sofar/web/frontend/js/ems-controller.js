// Compact Viewer panel for the Omarchy EMS controller.
// Communication is through the monitor backend proxy and dedicated tunnel.
// Stored-reference editing does not itself write inverter registers.
import {
  emsControllerStatus, emsControllerConfiguration,
  emsControllerSaveConfiguration, emsControllerAction,
  emsControllerControl, emsControllerProfiles,
  emsControllerProfileSave, emsControllerProfileDelete,
} from "./api.js";
import {bindExpandable, setExpandableDevice} from "./expandable-state.js";

const REFRESH_MS = 5000;
const DEFAULT_BOUNDS = {
  gdes_w: {min: -500, max: 400},
  blo_w: {min: -200, max: 400},
  bup_w: {min: 0, max: 400},
};
const PROFILE_FIELDS = ["mode", "gdes_w", "blo_w", "bup_w",
  "timeout_s", "timeout_action"];
const PROFILE_LABELS = {
  mode: "Operating mode", gdes_w: "Grid power target",
  blo_w: "Battery minimum", bup_w: "Maximum battery charging power",
  timeout_s: "Command timeout", timeout_action: "Timeout action",
};
const state = {
  open: false,
  deviceId: null,
  loaded: false,
  online: null,
  status: null,
  controlEnvelope: null,
  unified: null,
  events: [],
  profiles: [],
  profilesLoaded: false,
  needsProfiles: true,
  configuration: null,
  editing: false,
  dirty: false,
  busy: false,
  actionBusy: false,
  profileBusy: false,
  reconciling: false,
  statusInFlight: false,
  statusSeq: 0,
  statusController: null,
  panelStatusSignature: null,
  needsConfiguration: true,
  configurationSignature: null,
  drafts: {},
  guardedDrafts: {},
  profileDraft: null,
  profileDraftDirty: false,
  loadedProfileName: null,
  profilePreview: null,
  profileModal: {open: false, busy: false, preview: null, error: ""},
  restoreModal: {open: false, busy: false, error: ""},
  feedback: {tone: "", text: ""},
  manual: null,
  liveNodes: new Map(),
  message: "",
  error: "",
  timer: null,
  sections: {},
  profileEditorOpen: false,
  detailsOpen: false,
  restorationChoice: null,
  pendingControlTransition: null,
  pendingControlDevice: null,
  controlModeOverride: null,
  elements: {},
};
let refreshHook = null;
let windowListenersBound = false;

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

const MESSAGE_SEVERITY_ALIASES = {
  success: "success", verified: "success", good: "success", ok: "success",
  warning: "warning", warn: "warning",
  pending: "pending", progress: "pending", busy: "pending",
  error: "error", danger: "error", blocked: "error", failure: "error",
  failed: "error",
  info: "info", neutral: "info", "": "info",
};

export function normalizeMessageSeverity(tone) {
  const key = String(tone ?? "").trim().toLowerCase();
  return MESSAGE_SEVERITY_ALIASES[key] || "info";
}

/* Apply the shared semantic message standard from authoritative state/tone.
   Never classify by color or component origin; callers pass the actual
   meaning (info/success/pending/warning/error). */
export function applyMessageSeverity(node, tone) {
  if (!node) return "info";
  const severity = normalizeMessageSeverity(tone);
  node.dataset.severity = severity;
  node.dataset.tone = severity === "success" ? "good"
    : severity === "error" ? "danger" : severity;
  return severity;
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

function modeOperatorLabel(value) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return String(value);
  if ([0, 3, 4].includes(numeric)) return `${modeDisplayName(numeric)} (${numeric})`;
  return `Mode ${numeric}`;
}

function profileFieldValueText(key, value) {
  if (key === "mode") return modeOperatorLabel(value);
  if (value === null || value === undefined || value === "") return "—";
  const unit = key === "gdes_w" || key === "blo_w" || key === "bup_w"
    ? " W" : key === "timeout_s" ? " s" : "";
  return `${value}${unit}`;
}

function rawProfileFieldsText(profile) {
  if (!profile || typeof profile !== "object") return "—";
  return PROFILE_FIELDS.map(key => `${key}=${profile[key] ?? "—"}`).join(", ");
}

function timeoutFieldText(value, unit = " s") {
  if (value === null || value === undefined || value === "" || value === "—")
    return "—";
  return unit ? `${value}${unit}` : String(value);
}

let activeConfirmModal = null;

export function bindControlModalKeyboard(modal, card, onCancel) {
  modal.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      onCancel();
      return;
    }
    if (event.key !== "Tab") return;
    const selector = [
      "button:not([disabled]):not([hidden])", "[href]",
      "input:not([disabled]):not([type='hidden'])",
      "select:not([disabled])", "textarea:not([disabled])",
      "[tabindex]:not([tabindex='-1'])",
    ].join(",");
    const focusable = [...card.querySelectorAll(selector)].filter(node =>
      node.getClientRects().length > 0 &&
      getComputedStyle(node).visibility !== "hidden");
    if (!focusable.length) {
      event.preventDefault();
      if (!card.hasAttribute("tabindex")) card.setAttribute("tabindex", "-1");
      card.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey &&
        (document.activeElement === first ||
         !card.contains(document.activeElement))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey &&
        (document.activeElement === last ||
         !card.contains(document.activeElement))) {
      event.preventDefault();
      first.focus();
    }
  });
}

export function focusControlModal(modal, preferredSelector = null) {
  if (!modal || modal.hidden) return;
  const preferred = preferredSelector
    ? modal.querySelector(preferredSelector) : null;
  const target = preferred || modal.querySelector(
    "button:not([disabled]):not([hidden]), input:not([disabled]), " +
    "select:not([disabled]), textarea:not([disabled])");
  if (!target) return;
  try { target.focus(); } catch (error) { /* focus is best-effort */ }
}

function buildConfirmationTable(spec) {
  if (!spec || !Array.isArray(spec.rows) || !spec.rows.length) return null;
  const columns = Array.isArray(spec.columns) && spec.columns.length
    ? spec.columns : ["Setting", "Current", "Destination"];
  const table = el("div", {
    className: "control-transfer-table control-modal-table",
    role: "table", "aria-label": spec.ariaLabel || spec.title ||
      "Settings comparison",
  });
  if (spec.title) table.append(el("div", {
    className: "control-modal-table-title", role: "caption",
  }, spec.title));
  const head = el("div", {
    className: "control-transfer-row control-transfer-head", role: "row",
  });
  for (const column of columns)
    head.append(el("span", {role: "columnheader"}, column));
  table.append(head);
  for (const row of spec.rows) {
    const values = Array.isArray(row.values)
      ? row.values : (Array.isArray(row.cells) ? row.cells : []);
    const changed = Array.isArray(row.changed) ? row.changed : [];
    const node = el("div", {
      className: "control-transfer-row" +
        (changed.some(Boolean) ? " is-changed" : ""),
      role: "row", dataset: row.key ? {field: row.key} : {},
    });
    node.append(el("span", {
      className: "control-transfer-label", role: "rowheader",
    }, row.label || "—"));
    values.forEach((value, index) => node.append(el("strong", {
      className: changed[index] ? "control-transfer-changed" : "",
      role: "cell",
    }, value === null || value === undefined || value === "" ? "—" : value)));
    table.append(node);
  }
  return table;
}

function normalizeProfileForModal(source) {
  const raw = source && typeof source === "object" ? source : {};
  return {
    mode: raw.mode ?? raw.energy_storage_mode ?? null,
    gdes_w: raw.gdes_w ?? null,
    blo_w: raw.blo_w ?? null,
    bup_w: raw.bup_w ?? null,
    timeout_s: raw.timeout_s ?? raw.passive_timeout_s ?? null,
    timeout_action: raw.timeout_action ?? raw.passive_timeout_action ?? null,
  };
}

function profileComparisonTable(current, destination, {
  currentLabel = "Current verified", destinationLabel = "Destination",
  title = "",
} = {}) {
  const currentValues = normalizeProfileForModal(current);
  const destinationValues = normalizeProfileForModal(destination);
  const hasAny = PROFILE_FIELDS.some(key =>
    currentValues[key] !== null && currentValues[key] !== undefined ||
    destinationValues[key] !== null && destinationValues[key] !== undefined);
  if (!hasAny) return null;
  const rows = PROFILE_FIELDS.map(key => {
    const a = currentValues[key];
    const b = destinationValues[key];
    const changed = a !== null && a !== undefined && b !== null &&
      b !== undefined && Number(a) !== Number(b);
    return {
      key, label: PROFILE_LABELS[key],
      values: [profileFieldValueText(key, a), profileFieldValueText(key, b)],
      changed: [false, changed],
    };
  });
  return {title, columns: ["Setting", currentLabel, destinationLabel], rows};
}

export function requestControlConfirmation(options = {}) {
  if (activeConfirmModal) return Promise.resolve(false);
  return new Promise(resolve => {
    const tone = options.tone === "danger" ? "danger" :
      (options.tone === "warning" ? "warning" : "primary");
    const title = String(options.title || "Confirm control action");
    const actionLabel = String(options.actionLabel || "Confirm");
    const cancelLabel = String(options.cancelLabel || "Cancel");
    const modal = el("div", {
      className: "control-auth-modal control-modal-standard",
      id: "control-confirm-modal",
    });
    const card = el("section", {
      className: `control-card control-auth-dialog control-modal-card ` +
        `control-modal-${tone}`,
      id: "control-confirm-card", role: "dialog", "aria-modal": "true",
      "aria-labelledby": "control-confirm-title",
      "aria-describedby": "control-confirm-message", tabindex: "-1",
    });
    const head = el("div", {
      className: "control-auth-dialog-head control-modal-head",
    });
    const heading = el("div", {className: "control-modal-heading"});
    heading.append(
      el("span", {className: "control-modal-eyebrow"},
        options.eyebrow || "Control confirmation"),
      el("h3", {id: "control-confirm-title"}, title));
    const close = el("button", {
      type: "button", className: "control-modal-close",
      id: "control-confirm-close",
      "aria-label": "Close confirmation dialog",
    }, "Close");
    head.append(heading, close);
    const body = el("div", {
      className: "control-modal-body", id: "control-confirm-body",
    });
    body.append(el("p", {
      className: "control-modal-message", id: "control-confirm-message",
    }, options.message || "Review this action before confirming."));
    if (Array.isArray(options.facts) && options.facts.length) {
      const facts = el("dl", {className: "control-modal-facts"});
      for (const [label, value] of options.facts) {
        if (value === null || value === undefined || value === "") continue;
        facts.append(el("dt", {}, label), el("dd", {}, value));
      }
      if (facts.children.length) body.append(facts);
    }
    const table = buildConfirmationTable(options.table);
    if (table) body.append(table);
    if (Array.isArray(options.warnings) && options.warnings.length) {
      const warnings = el("ul", {
        className: "control-modal-warnings", id: "control-confirm-warnings",
        role: "list",
      });
      for (const warning of options.warnings)
        warnings.append(el("li", {}, warning));
      body.append(warnings);
    }
    if (Array.isArray(options.steps) && options.steps.length) {
      const stepList = el("ol", {
        className: "control-modal-steps", id: "control-confirm-steps",
      });
      for (const step of options.steps) stepList.append(el("li", {}, step));
      body.append(stepList);
    }
    if (options.details) {
      const details = el("details", {
        className: "control-modal-technical", id: "control-confirm-technical",
      });
      details.append(el("summary", {},
        options.detailsSummary || "Technical details"));
      const detailsBody = el("div", {
        className: "control-modal-technical-body",
      });
      const lines = Array.isArray(options.details)
        ? options.details : [options.details];
      for (const line of lines) {
        if (line === null || line === undefined || line === "") continue;
        detailsBody.append(el("p", {
          className: "control-modal-technical-line",
        }, String(line)));
      }
      details.append(detailsBody);
      if (options.detailsOpen === true) details.open = true;
      body.append(details);
    }
    const footer = el("div", {className: "control-modal-footer"});
    const cancel = el("button", {
      type: "button", className: "control-modal-cancel",
      id: "control-confirm-cancel",
    }, cancelLabel);
    const action = el("button", {
      type: "button",
      className: `control-modal-action ${
        tone === "danger" ? "control-restore-button" : "control-primary"}`,
      id: "control-confirm-action",
    }, actionLabel);
    footer.append(cancel, action);
    card.append(head, body, footer);
    modal.append(card);
    const previousFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement : null;
    let pending = null;
    let settled = false;
    const finish = confirmed => {
      if (settled) return;
      settled = true;
      if (activeConfirmModal === pending) activeConfirmModal = null;
      modal.hidden = true;
      modal.remove();
      if (previousFocus && document.contains(previousFocus) &&
          typeof previousFocus.focus === "function") {
        try { previousFocus.focus(); } catch (error) { /* best effort */ }
      }
      resolve(Boolean(confirmed));
    };
    pending = {modal, finish};
    activeConfirmModal = pending;
    close.addEventListener("click", () => finish(false));
    cancel.addEventListener("click", () => finish(false));
    action.addEventListener("click", () => {
      if (settled) return;
      action.disabled = true;
      cancel.disabled = true;
      close.disabled = true;
      finish(true);
    });
    modal.addEventListener("click", event => {
      if (event.target === modal) finish(false);
    });
    bindControlModalKeyboard(modal, card, () => finish(false));
    const host = document.getElementById("control-body") || document.body;
    host.append(modal);
    modal.hidden = false;
    window.setTimeout(() => {
      if (!settled) (tone === "danger" ? cancel : action).focus();
    }, 0);
  });
}

const SCHEDULE_READBACK_FIELDS = [
  "gdes_w", "blo_w", "bup_w", "timeout_s", "timeout_action",
];
const SCHEDULE_READBACK_MAX_AGE_S = 60.0;
const READBACK_REJECT_SOURCE_TOKENS = [
  "proposal", "preview", "review", "simulated", "plan",
];

function parseReadbackTimestamp(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function decodeSignedI32Words(words) {
  if (!Array.isArray(words) || words.length !== 2) return null;
  if (words.some(word => !Number.isInteger(word) || word < 0 || word > 0xFFFF))
    return null;
  const unsigned = ((words[0] << 16) | words[1]) >>> 0;
  return unsigned >= 0x80000000 ? unsigned - 0x100000000 : unsigned;
}

function finiteInteger(value) {
  return Number.isInteger(value) && !Number.isNaN(value) ? value : null;
}

/* Authoritative fresh FC03 readback for Passive parameters.
   The backend exposes session-only current_verified separately from the
   actual raw-word-verified readback in parameters[]. Prefer fresh raw-word
   evidence, then session-verified values; never use desired/proposed values. */
export function authoritativeScheduleReadback(payload, manual, session) {
  const values = {};
  const evidence = {};
  for (const key of SCHEDULE_READBACK_FIELDS) values[key] = null;
  const parameters = Array.isArray(payload?.parameters) ? payload.parameters : [];
  const referenceMs = parseReadbackTimestamp(manual?.live?.timestamp) ??
    parseReadbackTimestamp(payload?.live?.timestamp) ?? Date.now();
  for (const key of SCHEDULE_READBACK_FIELDS) {
    const parameter = parameters.find(item => item?.key === key);
    if (!parameter) continue;
    const readback = parameter.latest_verified_readback;
    const readbackValue = readback && typeof readback === "object"
      ? finiteInteger(readback.value) : null;
    const actualValue = finiteInteger(parameter.actual_physical_value);
    if (readbackValue === null && actualValue === null) continue;
    if (readbackValue !== null && actualValue !== null &&
        readbackValue !== actualValue) continue;
    const value = readbackValue ?? actualValue;
    if (value === null) continue;
    const rawWords = Array.isArray(readback?.raw_words)
      ? readback.raw_words : parameter.actual_raw_words;
    const width = key === "timeout_s" || key === "timeout_action" ? 1 : 2;
    if (!Array.isArray(rawWords) || rawWords.length !== width) continue;
    if (width === 1) {
      if (!Number.isInteger(rawWords[0]) ||
          rawWords[0] < 0 || rawWords[0] > 0xFFFF ||
          rawWords[0] !== value) continue;
    } else if (decodeSignedI32Words(rawWords) !== value) {
      continue;
    }
    const source = String(
      readback?.source ?? parameter.actual_source ?? "").toLowerCase();
    if (!source || READBACK_REJECT_SOURCE_TOKENS.some(
        token => source.includes(token))) continue;
    const observedAt = readback?.observed_at ?? parameter.actual_observed_at;
    const observedMs = parseReadbackTimestamp(observedAt);
    if (observedMs === null) continue;
    const ageS = (referenceMs - observedMs) / 1000;
    if (!Number.isFinite(ageS) || ageS < -1 ||
        ageS > SCHEDULE_READBACK_MAX_AGE_S) continue;
    values[key] = value;
    evidence[key] = {
      value, observed_at: observedAt, source: String(source),
      raw_words: [...rawWords], age_s: Math.max(0, Math.round(ageS * 10) / 10),
    };
  }
  const sessionValues = session?.current_verified_values || {};
  const controlValues = manual?.schedule_control?.current_verified || {};
  for (const key of SCHEDULE_READBACK_FIELDS) {
    if (values[key] !== null) continue;
    let fallback = finiteInteger(sessionValues?.[key]);
    if (fallback === null) fallback = finiteInteger(controlValues?.[key]);
    if (key === "bup_w" && fallback === null)
      fallback = finiteInteger(manual?.bup_control?.current_verified_bup_w);
    values[key] = fallback;
  }
  return {values, evidence};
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
    preflight_blocked: "Preflight conditions are not met",
    not_active: "EMS is not active",
    write_budget_reserved_for_restoration:
      "Activation would consume the write reserve for Stop & Restore",
    already_active: "EMS regulation is already active",
    already_active_or_recovery_required: "Not available in the current state",
    no_pending_reference_change: "Stored reference already matches the active applied profile",
    restoration_not_available: "No captured restoration obligation is available",
    no_unresolved_write: "No unresolved write requires reconciliation",
    not_in_manual_ownership: "Not in manual ownership state",
    restoration_obligation_active:
      "Restoration obligations remain; restore or reconcile before releasing to Local",
    ownership_active: "Controller ownership is still held",
    restoration_failed: "Restoration failure reconciliation is outstanding",
    feed_in_limit_scope_missing:
      "Autonomous authorization does not include the feed_in_limit scope",
    feed_in_limit_restoration_required:
      "Restore the captured feed-in limitation original before another apply",
    feed_in_limit_restoration_not_required:
      "No captured feed-in limitation restoration is pending",
    power_factor_scope_missing:
      "Autonomous authorization does not include the remote_power_block scope",
    power_factor_restoration_required:
      "Restore the captured remote-power block original before another apply",
    power_factor_restoration_not_required:
      "No captured remote-power block restoration is pending",
    peak_shaving_thresholds_scope_missing:
      "Autonomous authorization does not include the peak_shaving_thresholds scope",
    peak_shaving_thresholds_restoration_required:
      "Restore the captured Peak Shaving threshold original before another apply",
    peak_shaving_thresholds_restoration_not_required:
      "No captured Peak Shaving threshold restoration is pending",
    operating_mode_scope_missing:
      "Autonomous authorization does not include the operating_mode scope",
    operating_mode_restoration_required:
      "Restore the captured operating mode before another mode change",
    operating_mode_restoration_not_required:
      "No captured operating-mode restoration is pending",
    operating_mode_applicability_not_verified:
      "This function/mode combination is not verified for this device/firmware",
    peak_shaving_thresholds_require_self_use_mode_order:
      "Peak Shaving thresholds must be written in verified Self-use mode 0 before mode 4",
    peak_shaving_mode_4_requires_configured_thresholds:
      "Peak Shaving mode 4 requires configured 100..65535 W thresholds in Self-use first",
    operating_mode_peak_shaving_4_not_supported_for_device:
      "Peak Shaving mode 4 is not supported for this device identity",
    operating_mode_value_not_allowed:
      "Value is outside the authorized operating-mode scope",
    feed_in_limit_value_not_allowed:
      "Feed-in limit value is outside the authorized scope/bounds",
    power_factor_value_not_allowed:
      "Power factor is outside the authorized bounds (magnitude 0.80..1.00 p.u.)",
    peak_shaving_thresholds_value_not_allowed:
      "Peak Shaving thresholds are outside the authorized bounds",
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

function requestUnifiedRefresh() {
  if (refreshHook) {
    try { return Promise.resolve(refreshHook()); }
    catch (error) { console.error(error); return Promise.resolve(false); }
  }
  return Promise.resolve(false);
}

async function refreshAfterControlAction() {
  if (!state.open) return false;
  if (refreshHook) {
    try {
      const refreshed = await requestUnifiedRefresh();
      if (refreshed !== false) return true;
    } catch (error) {
      console.error(error);
    }
  }
  try {
    return await refreshStatus({force: true});
  } catch (error) {
    console.error(error);
    return false;
  }
}

function verifiedActionFeedback(action, result, label, {refreshed = false} = {}) {
  const configured = Boolean(state.status?.configured ??
    state.controlEnvelope?.configured ?? false);
  const stale = controlsAreStale();
  const controller = mergedController();
  const controlSummary = authoritativeControlMode(controller, {
    configured, staleControls: stale,
  });
  const regulationSummary = emsRegulationSummary(controller, {configured});
  const execution = controller?.execution || {};
  const resultMessage = String(result?.message || "").trim();
  if (!refreshed) {
    return {
      text: `${label} response received — resulting control state could not be refreshed; ` +
        "verify current status before relying on this result",
      tone: "warning",
    };
  }
  if (action === "stop-restore") {
    if (controlSummary.code === "local" && controlSummary.state === "local" && !stale) {
      const details = [];
      if (result?.restored_verified === true) {
        details.push("original settings restored and freshly verified");
      } else if (result?.changed === true || /restored and.*verified/i.test(resultMessage)) {
        details.push("original settings restored and verified");
      } else if (result?.no_change === true) {
        details.push("original settings already matched");
      }
      return {
        text: "EMS regulation ended — Local control active" +
          (details.length ? ` · ${details.join(" · ")}` : ""),
        tone: "good",
      };
    }
    return {
      text: "Stop & Restore response received — Local control not confirmed; " +
        "verify current status before relying on the result",
      tone: "warning",
    };
  }
  if (action === "release-manual-ownership") {
    if (controlSummary.code === "local" && controlSummary.state === "local" && !stale) {
      return {
        text: "Manual ownership released — Local control active" +
          (result?.physical_transmission === false
            ? " · no inverter write performed" : ""),
        tone: "good",
      };
    }
    return {
      text: "Manual ownership release response received — Local control not confirmed; " +
        "verify current status",
      tone: "warning",
    };
  }
  if (action === "manual-control") {
    if (controlSummary.code === "manual") {
      return {
        text: `Manual control active — autonomous EMS writes stopped · ${controlSummary.detail}`,
        tone: "good",
      };
    }
    return {
      text: "Manual control response received — Manual control not confirmed; verify current status",
      tone: "warning",
    };
  }
  if (action === "start" || action === "transfer-activate") {
    const activeVerified = execution.state === "active_regulation" &&
      execution.active_regulation === true &&
      execution.regulation_confirmed === true && !stale;
    if (activeVerified) {
      const supervised = Boolean(execution.supervised_commissioning ||
        execution.execution_mode === "supervised_commissioning");
      const base = action === "transfer-activate"
        ? (result?.no_change === true
          ? "Transfer complete — EMS regulation active"
          : "Manual settings transferred — EMS regulation active")
        : supervised
          ? "Supervised EMS regulation active — Fixed Passive profile verified"
          : "EMS regulation active — Fixed Passive profile verified";
      const preserved = execution.restoration_required === true
        ? " · restoration obligation preserved" : "";
      return {text: base + preserved, tone: "good"};
    }
    return {
      text: `${label} response received — EMS regulation not confirmed active; ` +
        "verify current status before relying on the result",
      tone: "warning",
    };
  }
  if (action === "pause") {
    const inactive = ["paused", "monitoring"].includes(execution.state) &&
      execution.active_regulation !== true &&
      execution.regulation_confirmed !== true && !stale;
    if (inactive) {
      const base = execution.state === "paused"
        ? "EMS regulation paused — settings unchanged"
        : "EMS regulation inactive — settings unchanged";
      const preserved = execution.restoration_required === true
        ? " · restoration obligation preserved" : "";
      return {text: base + preserved, tone: "good"};
    }
    return {
      text: "Pause response received — inactive EMS regulation not confirmed; verify current status",
      tone: "warning",
    };
  }
  if (action === "activate-reference") {
    const active = activeProfile(controller);
    const desired = controller?.configuration?.desired ||
      configValues().desired || {};
    if (active && sameProfile(active, desired) && !stale) {
      const noChange = result?.no_change === true || result?.changed === false;
      const preserved = execution.restoration_required === true
        ? " · restoration obligation preserved" : "";
      return {
        text: noChange
          ? "Stored reference already active — no write sent"
          : "Stored reference activated — active applied profile verified" + preserved,
        tone: "good",
      };
    }
    return {
      text: "Stored reference activation response received — active applied profile " +
        "not confirmed; verify current status",
      tone: "warning",
    };
  }
  if (action === "reconcile") {
    const text = resultMessage
      ? resultMessage.replace(/;\s*EMS stopped\.?/i, " — EMS regulation ended")
      : "Read-only reconciliation complete — no write was sent";
    return {text, tone: "good"};
  }
  if ([
    "apply-feed-in-limit", "restore-feed-in-limit",
    "apply-power-factor", "restore-power-factor",
    "apply-peak-shaving-thresholds", "restore-peak-shaving-thresholds",
    "set-operating-mode", "restore-operating-mode",
  ].includes(action)) {
    const text = resultMessage || guardedActionFeedbackMessage(action, result, label);
    return {text, tone: "good"};
  }
  const fallback = resultMessage || `${label} complete`;
  return {
    text: fallback.replace(/;\s*EMS stopped\.?/i, " — EMS regulation ended"),
    tone: "good",
  };
}

async function runExecutionAction(action, label, {
  confirmText = "", confirmTitle = "", confirmActionLabel = "",
  confirmMessage = "", confirmTable = null, confirmWarnings = [],
  confirmFacts = [], confirmDetails = "", confirmDetailsSummary = "",
  openManual = false, payload = {}, skipConfirm = false,
} = {}) {
  if (state.actionBusy || state.reconciling) return false;
  const stale = controlsAreStale();
  if (stale && action !== "stop-restore") {
    state.error = "Authoritative status is stale; wait for a fresh status before using this control.";
    state.message = "";
    state.feedback = {tone: "error", text: state.error};
    render();
    return false;
  }
  if (!skipConfirm &&
      (confirmText || confirmMessage || confirmTitle)) {
    const confirmed = await requestControlConfirmation({
      title: confirmTitle || label,
      actionLabel: confirmActionLabel || label,
      message: confirmMessage || confirmText,
      table: confirmTable,
      warnings: confirmWarnings,
      facts: confirmFacts,
      details: confirmDetails,
      detailsSummary: confirmDetailsSummary ||
        "Technical details — action and safety context",
      eyebrow: "Control action confirmation",
      tone: action === "stop-restore" ||
        action === "release-manual-ownership" ? "danger" : "primary",
    });
    if (!confirmed) return false;
  }
  state.actionBusy = true;
  if (["start", "transfer-activate", "manual-control", "stop-restore",
       "release-manual-ownership"].includes(action) &&
      typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("ari:control-mode-transition", {
      detail: {action, deviceId: state.deviceId},
    }));
  }
  state.message = "";
  state.error = "";
  state.feedback = {tone: "pending", text: `${label}…`};
  render();
  let succeeded = false;
  try {
    const result = await emsControllerAction(action, payload, state.deviceId);
    if (result?.request_status !== "success") {
      throw new Error(result?.message || `${label} was refused`);
    }
    const refreshed = await refreshAfterControlAction();
    const feedback = verifiedActionFeedback(action, result, label, {refreshed});
    state.message = feedback.text;
    state.feedback = {tone: feedback.tone, text: feedback.text};
    succeeded = true;
    if (openManual || action === "manual-control") {
      openManualControlPanel();
      window.dispatchEvent(new CustomEvent("ari:control-open-authorization"));
    }
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
  } catch (error) {
    state.error = sanitizeMessage(error, `${label} could not be completed`);
    state.feedback = {tone: "error", text: state.error};
  } finally {
    state.actionBusy = false;
    render();
  }
  return succeeded;
}

function mergedController() {
  const status = state.status || {};
  const base = status.controller || {};
  const unified = state.unified || state.controlEnvelope?.control || null;
  if (!unified || typeof unified !== "object" || !unified.contract) return base;
  const baseConfig = base.configuration || {};
  const unifiedConfig = unified.configuration || {};
  const baseExec = base.execution || {};
  const unifiedExec = unified.execution || {};
  const baseEvidence = base.evidence || {};
  const unifiedEvidence = unified.evidence || {};
  const restorationPreview = unified.restoration_preview ??
    unifiedExec.restoration_preview ?? baseExec.restoration_preview ??
    base.restoration_preview ?? null;
  return {
    ...base,
    ...unified,
    overall_status: unified.overall_status ?? base.overall_status,
    status_publication: unified.status_publication ?? base.status_publication ??
      status.status_publication,
    execution: {
      ...baseExec,
      ...unifiedExec,
      ownership: {
        ...(baseExec.ownership || {}),
        ...(unifiedExec.ownership || {}),
      },
      actions: unifiedExec.actions || baseExec.actions || {},
      restoration_preview: restorationPreview,
    },
    configuration: {
      ...baseConfig,
      ...unifiedConfig,
      actual: baseConfig.actual ?? unifiedConfig.actual,
      desired: unifiedConfig.desired ?? baseConfig.desired,
      differences: baseConfig.differences ?? unifiedConfig.differences ?? [],
      comparison_status: baseConfig.comparison_status ??
        unifiedConfig.comparison_status,
    },
    evidence: {
      ...baseEvidence,
      ...unifiedEvidence,
      battery: {...(baseEvidence.battery || {}),
        ...(unifiedEvidence.battery || {})},
      protection: {...(baseEvidence.protection || {}),
        ...(unifiedEvidence.protection || {})},
    },
    acquisition: base.acquisition,
    freshness: base.freshness,
    blockers: base.blockers || [],
    controller: base.controller,
    profiles: Array.isArray(state.profiles) && state.profiles.length
      ? state.profiles : (unified.profiles || base.profiles || []),
    restoration_preview: restorationPreview,
    communication: unified.communication ?? base.communication ?? {},
  };
}

function configValues() {
  const controller = mergedController();
  const desired = state.configuration?.configuration?.desired ||
    controller?.configuration?.desired ||
    controller?.profile?.desired || {};
  const actual = controller?.configuration?.actual || {};
  return {desired, actual};
}

function differenceFields() {
  const controller = mergedController();
  const differences = controller?.configuration?.differences || [];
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
  return formatProfile(values, {short: true});
}

function formatProfile(profile, {short = false} = {}) {
  if (!profile || typeof profile !== "object") return "—";
  const parts = [
    modeOperatorLabel(profile.mode),
    `Grid power target ${fmtValue(profile.gdes_w, "W")}`,
    `Battery minimum ${fmtValue(profile.blo_w, "W")}`,
    `Maximum battery charging power ${fmtValue(profile.bup_w, "W")}`,
  ];
  if (!short && (profile.timeout_s !== undefined || profile.timeout_action !== undefined)) {
    parts.push(`Command timeout ${timeoutFieldText(profile.timeout_s)}`);
    parts.push(`Timeout action ${profile.timeout_action ?? "—"}`);
  }
  return parts.join(" · ");
}

function sameProfile(a, b) {
  if (!a || !b) return false;
  return PROFILE_FIELDS.every(key => Number(a[key]) === Number(b[key]));
}

function activeProfile(controller = mergedController()) {
  const execution = controller?.execution || {};
  if (execution.active_profile && typeof execution.active_profile === "object")
    return {...execution.active_profile};
  const actual = controller?.configuration?.actual;
  if (actual && actual.mode !== null && actual.mode !== undefined) {
    const profile = {};
    for (const key of PROFILE_FIELDS) profile[key] = actual[key];
    if (PROFILE_FIELDS.every(key => profile[key] !== null &&
        profile[key] !== undefined && Number.isFinite(Number(profile[key]))))
      return profile;
  }
  return null;
}

function restorationPreview(controller = mergedController()) {
  return controller?.restoration_preview ||
    controller?.execution?.restoration_preview || null;
}

function stopRestoreApplicability(controller = mergedController(),
                                  {manualSessionActive = false} = {}) {
  const execution = controller?.execution || {};
  const availability = actionAvailability(execution, "stop-restore");
  if (!availability.available) return availability;
  if (manualSessionActive) {
    return {
      available: false,
      reason: "Manual session active — use Restore & finish to restore and " +
        "close the manual session before EMS Stop & Restore",
    };
  }
  if (execution.restoration_required !== true) {
    return {
      available: false,
      reason: "No captured restoration obligation is active",
    };
  }
  const original = execution.original_snapshot;
  const preview = restorationPreview(controller);
  if (original && original.present === false) {
    return {
      available: false,
      reason: "Captured original restoration snapshot is unavailable",
    };
  }
  if (!original && !(preview && preview.available)) {
    return {
      available: false,
      reason: "Restoration destination preview is unavailable",
    };
  }
  return availability;
}

function manualTransferAvailability(controller = mergedController(),
                                    {staleControls = false} = {}) {
  const status = state.status || {};
  const configured = Boolean(status.configured ??
    state.controlEnvelope?.configured ?? false);
  if (!configured) {
    return {
      available: false,
      reason: "EMS Controller proxy is not configured for this Viewer.",
    };
  }
  if (state.online !== true || !controller) {
    return {
      available: false,
      reason: "EMS Controller is offline or authoritative status is unavailable.",
    };
  }
  if (staleControls || controlsAreStale()) {
    return {
      available: false,
      reason: "Wait for fresh authoritative controller status before transferring settings.",
    };
  }
  const execution = controller.execution || {};
  const info = executionStateInfo(controller);
  if (info.state === "active_regulation" || info.regulationConfirmed ||
      execution.ownership?.held === true) {
    return {
      available: false,
      reason: "EMS regulation is active — take manual control before " +
        "transferring verified manual settings.",
    };
  }
  return {available: true, reason: ""};
}

export function emsManualTransferAvailability() {
  return manualTransferAvailability(mergedController());
}

function profileDraftValues() {
  const draft = state.profileDraft;
  if (!draft) return null;
  return {...draft};
}

function validateProfileDraft() {
  const draft = state.profileDraft;
  const bounds = state.unified?.configuration?.editable_bounds ||
    state.configuration?.configuration?.editable_bounds || DEFAULT_BOUNDS;
  if (!draft) return {valid: false, error: "No automatic profile draft loaded."};
  const values = {};
  for (const key of PROFILE_FIELDS) {
    const raw = String(draft[key] ?? "").trim();
    if (raw === "" || !/^[+-]?\d+$/.test(raw)) {
      return {valid: false, error: `${PROFILE_LABELS[key]}: integer value required`};
    }
    const value = Number(raw);
    if (!Number.isInteger(value)) {
      return {valid: false, error: `${PROFILE_LABELS[key]}: integer value required`};
    }
    if (bounds[key] && (value < Number(bounds[key].min) ||
        value > Number(bounds[key].max))) {
      return {valid: false, error: `${PROFILE_LABELS[key]} must be within ` +
        `${bounds[key].min}..${bounds[key].max} ${bounds[key].unit || "W"}`.trim()};
    }
    values[key] = value;
  }
  if (values.mode !== 3)
    return {valid: false, error: "Fixed Passive requires operating mode Passive (3)"};
  if (values.timeout_s !== 0 || values.timeout_action !== 0)
    return {valid: false, error:
      "Command timeout and Timeout action are fixed at 0/0"};
  if (values.blo_w > values.bup_w)
    return {valid: false, error:
      "Battery minimum must be <= Maximum battery charging power"};
  return {valid: true, values};
}

function profileApplyAvailability() {
  const controller = mergedController();
  const execution = controller?.execution || {};
  const legacy = !hasActiveProfileContract(controller);
  const configured = Boolean(state.status?.configured ?? state.controlEnvelope?.configured ?? true);
  if (!configured) return {available: false,
    reason: "EMS Controller is not configured for this Viewer"};
  if (state.online === false) return {available: false,
    reason: "EMS Controller is offline"};
  if (legacy) return {available: false,
    reason: "Controller lacks the active-profile/pending-reference contract"};
  if (controlsAreStale()) return {available: false,
    reason: "Authoritative status is stale/timeout; wait for fresh status"};
  if (!state.online) return {available: false,
    reason: "Waiting for authoritative controller status"};
  const rawState = execution.current_status?.state || execution.state;
  if (rawState !== "active_regulation" || execution.regulation_confirmed !== true)
    return {available: false,
      reason: "Review & apply requires verified active automatic regulation"};
  if (execution.supervised_commissioning || execution.execution_mode ===
      "supervised_commissioning")
    return {available: false,
      reason: "Supervised commissioning supports only Start EMS and Stop & Restore"};
  if (!activeProfile(controller)) return {available: false,
    reason: "Active applied profile is unavailable"};
  const validation = validateProfileDraft();
  if (!validation.valid) return {available: false, reason: validation.error};
  if (sameProfile(validation.values, activeProfile(controller)))
    return {available: false, reason: "No changes from the active applied profile"};
  return {available: true, reason: "Ready for read-only preview before explicit confirmation"};
}

function namedProfileValidation() {
  const draft = state.profileDraft || {};
  const validation = validateProfileDraft();
  if (!validation.valid) return validation;
  const name = String(state.elements.profileName?.value || "").trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._ -]{0,47}$/.test(name))
    return {valid: false,
      error: "Profile name must be 1..48 chars: letters, digits, spaces, dot, underscore or hyphen"};
  return {valid: true, name, values: validation.values};
}

function setFeedback(tone, text) {
  state.feedback = {tone: normalizeMessageSeverity(tone), text: text || ""};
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
  const title = document.getElementById("ems-controller-title");
  const subtitle = document.getElementById("ems-controller-subtitle");
  const status = state.status || {};
  const controller = mergedController() || null;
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
  if (node) node.textContent = summary;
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
  details.append(el("summary", {}, title));
  const body = el("div", {className: "ems-collapsible-body"});
  builder(body);
  details.append(body);
  bindExpandable(details, `inverter-control:ems:${key}`, {
    defaultOpen: open !== null ? Boolean(open) : false,
  });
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
    ["gdes_w", "Grid power target", "W", false],
    ["blo_w", "Battery minimum", "W", false],
    ["bup_w", "Maximum battery charging power", "W", false],
    ["mode", "Operating mode", "", true],
    ["timeout_s", "Command timeout", "s", true],
    ["timeout_action", "Timeout action", "", true],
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
    "Passive (3), Command timeout 0 and Timeout action 0 are fixed by the Fixed Passive profile. " +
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
        ? "Unsupported here: Fixed Passive profile fixes operating mode Passive (3)"
        : "Unsupported here: Fixed Passive profile fixes Command timeout / Timeout action 0/0";
    }
  }
  const actions = el("div", {className: "ems-config-actions"});
  const save = el("button", {type: "submit", className: "ems-primary",
    title: staleControls
      ? "Disabled while authoritative status is stale/timeout; await fresh status"
      : (legacyController
        ? "Disabled: controller lacks the active-profile/pending-reference contract"
        : "Persist stored reference values on Omarchy")},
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
    const label = PROFILE_LABELS[key] || inputs[key].name;
    const raw = String(inputs[key].value ?? "").trim();
    if (raw === "" || !/^[+-]?\d+$/.test(raw)) {
      state.error = `${label}: integer value required`;
      state.message = "";
      render();
      return;
    }
    const value = Number(raw);
    if (!Number.isInteger(value)) {
      state.error = `${label}: integer value required`;
      state.message = "";
      render();
      return;
    }
    if (bounds[key] && (value < Number(bounds[key].min) ||
        value > Number(bounds[key].max))) {
      state.error = `${label} must be within ` +
        `${bounds[key].min}..${bounds[key].max} ${bounds[key].unit || ""}`.trim();
      state.message = "";
      render();
      return;
    }
    payload[key] = value;
  }
  if (payload.blo_w > payload.bup_w) {
    state.error = "Battery minimum must be <= Maximum battery charging power";
    state.message = "";
    render();
    return;
  }
  state.busy = true;
  state.error = "";
  state.message = "Saving and confirming configuration readback…";
  render();
  try {
    const result = await emsControllerSaveConfiguration(payload, state.deviceId);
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

function manualRuntime() {
  const manualState = state.manual || {};
  const payload = manualState.payload || null;
  const manual = payload?.manual_research || {};
  return {
    manualState, payload, manual,
    session: payload?.session || null,
    operator: manual.operator_status || {},
    guard: manual.ems_guard || {},
    auth: manual.authorization || {},
  };
}

function modeDisplayName(mode) {
  const value = Number(mode);
  if (value === 0) return "Self-use";
  if (value === 3) return "Passive";
  if (value === 4) return "Peak Shaving";
  return "Mode";
}

function profileModeValue(profile) {
  const raw = profile?.mode ?? profile?.energy_storage_mode;
  const value = Number(raw);
  return raw !== null && raw !== undefined && [0, 3, 4].includes(value)
    ? value : null;
}

function formatDestinationProfile(profile, fallbackLabel = "") {
  if (!profile || typeof profile !== "object") return fallbackLabel || "Destination unavailable";
  const mode = profileModeValue(profile);
  const label = fallbackLabel ? `${fallbackLabel} — ` : "";
  if (mode === 0) {
    const schedule = profile.gdes_w !== undefined || profile.blo_w !== undefined ||
      profile.bup_w !== undefined
      ? ` · Grid power target ${fmtValue(profile.gdes_w, "W")} · ` +
        `Battery minimum ${fmtValue(profile.blo_w, "W")} · ` +
        `Maximum battery charging power ${fmtValue(profile.bup_w, "W")}`
      : "";
    return `${label}${modeOperatorLabel(0)}${schedule}`;
  }
  if (mode === 3) {
    return `${label}${modeOperatorLabel(3)} · Grid power target ${fmtValue(profile.gdes_w, "W")} · ` +
      `Battery minimum ${fmtValue(profile.blo_w, "W")} · ` +
      `Maximum battery charging power ${fmtValue(profile.bup_w, "W")}`;
  }
  if (mode === 4) {
    return `${label}${modeOperatorLabel(4)} · ` +
      `Import limit ${fmtValue(profile.peak_shaving_threshold_1_w, "W")} · ` +
      `Export limit ${fmtValue(profile.peak_shaving_threshold_2_w, "W")}`;
  }
  return fallbackLabel || "Verified destination unavailable";
}

function manualRestorationDestination(payload) {
  const manual = payload?.manual_research || {};
  const restoration = manual.restoration || {};
  const session = payload?.session || null;
  const label = restoration.destination_label ||
    session?.restoration_destination_label || "Captured original";
  const destination = restoration.destination ||
    session?.restoration_destination || "";
  if (destination === "mode_only_self_use" || /mode only/i.test(String(label))) {
    return {label: "Self-use (0), mode only", text: "Self-use (0), mode only"};
  }
  const original = restoration.original_values || session?.original_values || null;
  if (original && typeof original === "object") {
    const mode = profileModeValue(original);
    const timeout = original.timeout_s ?? original.passive_timeout_s ?? "—";
    const action = original.timeout_action ?? original.passive_timeout_action ?? "—";
    return {
      label: "Captured original",
      text: `Captured original — ${formatDestinationProfile(original, "").replace(/^ — /, "")}` +
        ` · Command timeout ${timeoutFieldText(timeout)} · Timeout action ${action}`,
    };
  }
  return {label: label || "Captured original", text: String(label || "Captured original")};
}

function emsRestorationDestination(controller) {
  const preview = restorationPreview(controller);
  if (!preview?.available || !preview.destination) return null;
  const dest = preview.destination;
  const mode = profileModeValue(dest);
  const timeout = dest.timeout_s ?? "—";
  const action = dest.timeout_action ?? "—";
  return {
    label: "Captured original",
    text: `${formatDestinationProfile(dest)} · Command timeout ${timeoutFieldText(timeout)} · ` +
      `Timeout action ${action}`,
    short: formatDestinationProfile(dest),
    mode,
  };
}

function storedTargetForOverview(controller) {
  const configured = Boolean(state.status?.configured ??
    state.controlEnvelope?.configured ?? false);
  if (!configured) return "Not configured";
  const desired = state.configuration?.configuration?.desired ||
    controller?.configuration?.desired ||
    controller?.profile?.desired || null;
  if (!desired || typeof desired !== "object") return "Stored target unavailable";
  const mode = profileModeValue(desired);
  if (mode === null) return "Stored target unavailable";
  const timeout = desired.timeout_s ?? "—";
  const action = desired.timeout_action ?? "—";
  return `${formatDestinationProfile(desired)} · Command timeout ${timeoutFieldText(timeout)} · ` +
    `Timeout action ${action}`;
}

function externalRegulationActive(controller) {
  const execution = controller?.execution || {};
  return Boolean(
    execution.regulation_confirmed ||
    execution.ownership?.held === true ||
    execution.active_regulation === true ||
    ["active_regulation", "paused", "recovering", "activating",
      "starting", "restoring"].includes(execution.state)
  );
}

function actualModeForOverview(controller) {
  const {manualState, payload} = manualRuntime();
  const manual = payload?.manual_research || {};
  const modeControl = manual.mode_control || {};
  const liveMode = manual.live?.values?.energy_management_mode;
  const actual = controller?.configuration?.actual || {};
  const lastVerified = controller?.execution?.last_verified_actual || {};
  const active = activeProfile(controller) || {};
  const controllerCandidates = [
    active.mode,
    actual.mode,
    lastVerified.mode,
  ];
  const manualCandidates = [
    manualState.verifiedModeNumber,
    modeControl.actual_physical_mode,
    liveMode,
  ];
  const candidates = externalRegulationActive(controller)
    ? [...controllerCandidates, ...manualCandidates]
    : [...manualCandidates, ...controllerCandidates];
  for (const value of candidates) {
    if (value !== null && value !== undefined &&
        [0, 3, 4].includes(Number(value))) return Number(value);
  }
  return null;
}

function selectedModeForOverview(controller) {
  const {manualState} = manualRuntime();
  const actual = actualModeForOverview(controller);
  const raw = manualState.selectedMode;
  const selected = raw !== null && raw !== undefined &&
    [0, 3, 4].includes(Number(raw)) ? Number(raw) : actual;
  return {
    actual,
    selected,
    pending: actual !== null && selected !== null && selected !== actual,
  };
}

function storedActiveProfile(controller = mergedController()) {
  const profile = controller?.execution?.active_profile;
  if (!profile || typeof profile !== "object") return null;
  const normalized = normalizeProfileForModal(profile);
  return PROFILE_FIELDS.every(key =>
    normalized[key] !== null && normalized[key] !== undefined &&
    Number.isFinite(Number(normalized[key]))) ? normalized : null;
}

function startTargetProfile(controller = mergedController()) {
  const execution = controller?.execution || {};
  const rawState = execution.current_status?.state ||
    execution.state || "monitoring";
  const active = storedActiveProfile(controller);
  if (["active_regulation", "manual_ownership", "paused", "fault"]
      .includes(rawState) && active) return active;
  return configValues().desired || {};
}

function verifiedManualProfileForTransfer() {
  const {payload, manual, session} = manualRuntime();
  const sessionValues = session?.current_verified_values || {};
  const control = manual.schedule_control?.current_verified || {};
  const readback = authoritativeScheduleReadback(
    payload, manual, session).values || {};
  const modeControl = manual.mode_control || {};
  const pick = (...values) => {
    for (const value of values) {
      if (Number.isInteger(value) && !Number.isNaN(value)) return value;
    }
    return null;
  };
  const profile = {
    mode: pick(sessionValues.energy_storage_mode,
      modeControl.current_verified_mode,
      modeControl.actual_physical_mode),
    gdes_w: pick(sessionValues.gdes_w, control.gdes_w, readback.gdes_w),
    blo_w: pick(sessionValues.blo_w, control.blo_w, readback.blo_w),
    bup_w: pick(sessionValues.bup_w, control.bup_w, readback.bup_w),
    timeout_s: pick(sessionValues.timeout_s, control.timeout_s,
      readback.timeout_s),
    timeout_action: pick(sessionValues.timeout_action, control.timeout_action,
      readback.timeout_action),
  };
  return PROFILE_FIELDS.every(key => Number.isInteger(profile[key]))
    ? profile : null;
}

function appliedProfileForOverview(controller) {
  const {payload, manualState} = manualRuntime();
  const actual = controller?.configuration?.actual || {};
  const active = activeProfile(controller) || {};
  const manual = payload?.manual_research || {};
  const sessionValues = payload?.session?.current_verified_values || {};
  const schedule = manual.schedule_control?.current_verified || {};
  const fresh = authoritativeScheduleReadback(
    payload, manual, payload?.session || null).values;
  const value = (...candidates) => {
    for (const item of candidates) {
      if (item !== null && item !== undefined && item !== "") return item;
    }
    return null;
  };
  const mode = selectedModeForOverview(controller).actual;
  const external = externalRegulationActive(controller);
  const profileValue = key => external
    ? value(active[key], actual[key], lastValue(controller, key),
        fresh?.[key], schedule[key], sessionValues[key])
    : value(actual[key], active[key], fresh?.[key],
        lastValue(controller, key), schedule[key], sessionValues[key]);
  return {
    mode,
    gdes_w: profileValue("gdes_w"),
    blo_w: profileValue("blo_w"),
    bup_w: profileValue("bup_w"),
    timeout_s: value(controller?.configuration?.actual?.timeout_s,
      fresh?.timeout_s),
    timeout_action: value(controller?.configuration?.actual?.timeout_action,
      fresh?.timeout_action),
    manualMode: manualState.verifiedModeNumber,
  };
}

function lastValue(controller, field) {
  return controller?.execution?.last_verified_actual?.[field];
}

function profilePlainSummary(profile) {
  const mode = profileModeValue(profile);
  const value = (number, unit = "W") => number === null || number === undefined
    ? "—" : `${number} ${unit}`;
  const modeValue = profileModeValue(profile);
  if (modeValue === 0) {
    return "Self-use (0) · inverter manages battery charging and grid exchange";
  }
  if (modeValue === 3) {
    return `Passive (3) · Grid power target ${value(profile.gdes_w)} · ` +
      `Battery minimum ${value(profile.blo_w)} · ` +
      `Maximum battery charging power ${value(profile.bup_w)}`;
  }
  if (modeValue === 4) {
    return "Peak Shaving (4) · commissioned import/export limits";
  }
  return "Current applied settings unavailable";
}

function manualControlContext(controller = mergedController()) {
  const {manual, session, operator, guard, auth} = manualRuntime();
  const execution = controller?.execution || {};
  const local = controller?.acquisition?.snapshot?.ownership || {};
  const lease = local.lease || {};
  const manualLease = Boolean(
    local.local_acquisition_paused_for_manual ||
    lease.mode === "manual_control" ||
    lease.mode === "diagnostics_reserved" ||
    String(lease.owner_id || "").startsWith("viewer-manual-control"));
  const manualOwnership = Boolean(
    session || manualLease || guard.state === "manual_ownership" ||
    operator.state === "manual_ownership" ||
    execution.state === "manual_ownership" ||
    execution.current_status?.state === "manual_ownership");
  return {
    manual, session, operator, guard, auth, manualLease, manualOwnership,
    manualSessionActive: Boolean(session),
  };
}

function emsRegulationStatus(controller) {
  const status = state.status || {};
  const execution = controller?.execution || {};
  const currentStatus = execution.current_status || {};
  const ownership = execution.ownership || {};
  const rawState = currentStatus.state || execution.state || "";
  const online = state.online === true && Boolean(controller);
  const holdingOwnership = Boolean(
    online && ownership.held === true &&
    ownership.mode === "autonomous_control");
  const activeRegulation = Boolean(
    online && (rawState === "active_regulation" ||
      execution.active_regulation === true || holdingOwnership));
  const monitoring = Boolean(
    online && !activeRegulation && !holdingOwnership &&
    (rawState === "monitoring" || rawState === "ready" ||
      rawState === ""));
  const startAction = execution.actions?.start || {};
  const startBlockers = Array.isArray(startAction.blockers)
    ? startAction.blockers
    : (Array.isArray(execution.start_readiness?.blockers)
      ? execution.start_readiness.blockers : []);
  return {
    online, rawState, holdingOwnership, activeRegulation, monitoring,
    notRunning: !online,
    startAvailable: Boolean(online && startAction.available === true),
    startReason: startAction.reason || "",
    startBlockers,
  };
}

function overviewOwnership(controller, ownershipOverride = null) {
  const {manual, session, operator, guard, auth, manualOwnership} =
    manualControlContext(controller);
  const execution = controller?.execution || {};
  const own = execution.ownership || {};
  const ems = emsRegulationStatus(controller);
  const actualManual = Boolean(manualOwnership || ownershipOverride === "manual");
  if (actualManual) {
    const sessionId = session?.session_id ? String(session.session_id) : "";
    const label = session
      ? `Manual control · Manual ownership (session ${sessionId ? sessionId.slice(0, 8) : "active"}) · not active EMS regulation`
      : "Manual control · Manual ownership (no active session) · not active EMS regulation";
    const parts = [];
    if (manual?.authorization) parts.push(auth.granted ? "manual authority granted" : "manual authority absent");
    if (manual?.budget?.commands_available_for_experiments !== undefined)
      parts.push(`commands ${manual.budget.commands_available_for_experiments}`);
    if (guard.state && guard.state !== "manual_ownership") parts.push(`EMS guard ${guard.state}`);
    if (operator.state) parts.push(operator.state.replaceAll("_", " "));
    return {
      state: "manual", label,
      detail: parts.join(" · ") || "Automatic EMS writes are not controlling the inverter.",
      title: parts.join(" · ") || label,
    };
  }
  if (ems.activeRegulation || ems.holdingOwnership) {
    const executionAuth = execution.authorization || {};
    const details = [
      `Automatic authority: ${executionAuth.valid ? "authorization valid" : "authorization invalid"}`,
      `writes ${fmtValue(execution.write_count_boot)}/${fmtValue(execution.max_writes_per_boot)}`,
      `normal headroom ${fmtValue(execution.normal_write_headroom)}`,
      `restore reserve ${fmtValue(execution.restoration_write_reserve)}`,
      `restoration obligation ${execution.restoration_required ? "preserved" : "none"}`,
    ];
    if (execution.write_management?.mode)
      details.push(`write policy ${execution.write_management.mode}`);
    return {
      state: "automatic",
      label: "External EMS · Automatic EMS regulation active",
      detail: details.join(" · "), title: details.join(" · "),
    };
  }
  if (ems.monitoring) {
    const blockers = ems.startBlockers.length
      ? ` · start blockers: ${ems.startBlockers.join(", ")}`
      : "";
    return {
      state: "locked",
      label: "Inverter itself · Locked — EMS controller running (monitoring, not regulating)",
      detail: `No active external regulation · Locked` + blockers,
      title: `Controller state: ${ems.rawState || "monitoring"} · start ` +
        `${ems.startAvailable ? "available" : (ems.startReason || "unavailable")}` + blockers,
    };
  }
  if (ems.notRunning) {
    const configured = state.status?.configured ?? state.controlEnvelope?.configured;
    if (configured === false) {
      return {
        state: "locked",
        label: "Inverter itself · No external EMS configured",
        detail: "Inverter operates in its own setting; manual operator control is available after authorization",
        title: "No external EMS controller configured",
      };
    }
    return {state: "offline", label: "Unknown regulator · EMS controller not running",
      detail: "Controller status unavailable", title: "Controller status unavailable"};
  }
  if (execution.state === "paused") {
    return {state: "locked", label: "External EMS · Paused",
      detail: "Automatic regulation paused; settings unchanged",
      title: "Automatic regulation paused"};
  }
  if (auth.granted) {
    return {state: "locked", label: "Inverter itself · Locked — manual session not active",
      detail: "Authorization granted; session not active", title: "Authorization granted; session not active"};
  }
  return {state: "locked", label: "Inverter itself · Locked — read-only",
    detail: "Manual session authorization required", title: "Authorization required; no active external regulation"};
}

function overviewOperation(controller, ownership) {
  const {manualState, operator} = manualRuntime();
  const execution = controller?.execution || {};
  const info = executionStateInfo(controller);
  if (ownership?.state === "manual") {
    const label = "Manual control active" +
      (manualState.verifiedMode
        ? ` · verified operating mode ${modeOperatorLabel(manualState.verifiedMode)}`
        : "") +
      (operator.state ? ` · ${operator.state.replaceAll("_", " ")}` : "");
    const detail = [manualState.operatorState,
      manualState.operatorStateDetail, manualState.statusBadge]
      .filter(Boolean).join(" · ");
    return {label, detail: detail || "Automatic EMS writes are not controlling the inverter."};
  }
  if (state.online === true && controller &&
      (execution.state || execution.current_status || controller.contract)) {
    let label = info.label;
    if (info.regulationConfirmed) label += " · confirmed";
    if (info.activeUnconfirmed) label += " · unconfirmed";
    if (state.status?.persistent_timeout) label += " · last known (unreachable)";
    else if (state.status?.transient_timeout) label += " · last known (timeout)";
    else if (controller && !publicationIsFresh(controller)) label += " · stale publication";
    if (execution.supervised_commissioning || info.supervised)
      label += " · supervised";
    const details = [];
    if (execution.active_profile)
      details.push(`Automatic Fixed Passive profile ${formatProfile(execution.active_profile, {short: true})}`);
    if (execution.reason) details.push(String(execution.reason).replaceAll("_", " "));
    if (execution.ownership?.held)
      details.push(`ownership held by ${execution.ownership.owner_id || "controller"}`);
    return {label, detail: details.join(" · ")};
  }
  return {
    label: manualState.operatorState || "No control state",
    detail: [manualState.operatorStateDetail, manualState.verifiedMode]
      .filter(Boolean).join(" · ") ||
      "EMS Controller is not configured or unavailable.",
  };
}

function formatRemainingLabel(value) {
  const seconds = Number(value);
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  const minutes = Math.max(0, Math.ceil(seconds / 60));
  if (minutes >= 60) return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return `${minutes} min`;
}

function manualAuthorizationSummary(manual, session, auth) {
  if (manual?.restoration_renewal_available) {
    return {
      text: session
        ? "Restoration authorization required to finish session"
        : "Restoration authorization required",
      tone: "warning",
    };
  }
  if (auth?.granted) {
    const label = auth.purpose === "restore_only"
      ? "Restoration-only authorization" : "Authorization active";
    if (session) {
      const remaining = auth.remaining_s ?? auth.session_remaining_s;
      const remainingText = remaining !== null && remaining !== undefined
        ? formatRemainingLabel(remaining) : "";
      return {
        text: `${label} · session active` +
          (remainingText ? ` · ${remainingText} remaining` : ""),
        tone: "good",
      };
    }
    return {text: `${label} · session not started`, tone: "neutral"};
  }
  if (session) return {text: "Session active · authorization inactive", tone: "warning"};
  if (auth?.error) return {text: "Authorization invalid — re-authorize", tone: "danger"};
  return {text: "Authorization required · session not started", tone: "warning"};
}

function authoritativeControlMode(controller, {
  configured = false, staleControls = false,
} = {}) {
  const manualContext = manualControlContext(controller);
  const {manual, session, auth} = manualRuntime();
  const ems = emsRegulationStatus(controller);
  const execution = controller?.execution || {};
  const info = executionStateInfo(controller);
  const stateName = ems.rawState || execution.state || "monitoring";
  const restorationObligation = Boolean(
    execution.restoration_required === true ||
    execution.feed_in_limit_restoration_required === true ||
    execution.power_factor_restoration_required === true ||
    execution.peak_shaving_restoration_required === true ||
    execution.operating_mode_restoration_required === true);
  const restorationFailed = execution.restoration_failed === true;
  const unresolved = Boolean(
    execution.unresolved_write || execution.recovery_required === true ||
    restorationFailed || execution.state_persistence_failed === true ||
    execution.execution_state_corrupt === true);
  const actionPendingText = state.actionBusy
    ? "Control action in progress — verify resulting state"
    : state.pendingControlTransition === "local"
      ? "Restoring manual session before Local control"
      : "";
  const overridePendingText = state.controlModeOverride === "manual"
    ? "Manual authorization pending — authoritative control mode unchanged"
    : state.controlModeOverride
      ? `Pending ${state.controlModeOverride} selection — not applied`
      : "";
  const pendingText = [overridePendingText, actionPendingText]
    .filter(Boolean).join(" · ");
  const pending = Boolean(pendingText);
  const stale = Boolean(configured && (staleControls ||
    state.status?.transient_timeout || state.status?.persistent_timeout));
  const appendDetail = (base, extra) => [base, extra].filter(Boolean).join(" · ");
  if (manualContext.manualOwnership || manualContext.manualSessionActive) {
    const authContext = manualAuthorizationSummary(manual, session, auth);
    let detail = authContext.text;
    if (restorationObligation) detail += " · restoration obligation pending";
    if (unresolved) {
      detail += restorationFailed
        ? " · restoration failed — recovery required"
        : " · recovery/reconciliation required";
    }
    if (actionPendingText) detail += ` · ${actionPendingText}`;
    return {
      code: "manual", value: "Manual", detail,
      tone: unresolved ? "danger" : "warning",
      ownership: "manual", state: "manual",
      pending: Boolean(actionPendingText),
      authTone: authContext.tone, rawState: stateName,
    };
  }
  if (configured && (!controller || state.online !== true)) {
    const timeout = Boolean(state.status?.transient_timeout ||
      state.status?.persistent_timeout);
    return {
      code: "unavailable", value: "Unavailable",
      detail: appendDetail(
        timeout ? "EMS controller unreachable — control mode unavailable"
          : "EMS controller offline — control mode unavailable",
        pendingText),
      tone: "danger", ownership: "offline", state: "unavailable",
      pending, rawState: stateName,
    };
  }
  if (unresolved || restorationFailed ||
      (!ems.activeRegulation && !ems.holdingOwnership &&
        restorationObligation &&
        !["starting", "activating", "restoring", "recovering",
          "communication_lost"].includes(stateName))) {
    const reason = restorationFailed
      ? "Restoration failed — recovery required before control"
      : execution.unresolved_write
        ? "Unresolved physical write — read-only reconciliation required"
        : execution.recovery_required
          ? "Recovery required — reconcile or restore before control"
          : "Restoration obligation outstanding — Local control not clean";
    return {
      code: "blocked", value: "Blocked", detail: appendDetail(reason, pendingText),
      tone: "danger", ownership: "offline", state: "blocked",
      pending, rawState: stateName,
    };
  }
  const emsOwnedOrState = Boolean(
    ems.activeRegulation || ems.holdingOwnership ||
    ["starting", "activating", "recovering", "restoring", "paused",
      "communication_lost", "fault", "recovery_required"].includes(stateName));
  if (emsOwnedOrState) {
    let detail;
    let tone = "good";
    if (["starting", "activating", "restoring", "recovering"].includes(stateName)) {
      detail = `${info.label} — transitional state`;
      tone = "warning";
    } else if (stateName === "paused") {
      detail = "Paused — restoration obligation preserved";
      tone = "warning";
    } else if (["communication_lost", "fault", "recovery_required"].includes(stateName)) {
      detail = `${info.label} — recovery required before further control`;
      tone = "danger";
    } else if (info.activeUnconfirmed) {
      detail = "Active regulation unconfirmed — fresh verification required";
      tone = "warning";
    } else if (info.regulationConfirmed || execution.regulation_confirmed === true) {
      detail = info.supervised
        ? "Supervised commissioning active" : "Autonomous Fixed Passive regulation";
      tone = "good";
    } else {
      detail = info.label || "EMS control";
      tone = "warning";
    }
    if (staleControls) detail += " · status stale — last known";
    if (pendingText) detail += ` · ${pendingText}`;
    return {
      code: "ems", value: "EMS", detail, tone,
      ownership: "automatic", state: "ems", pending, rawState: stateName,
    };
  }
  if (["monitoring", "ready", ""].includes(stateName)) {
    let detail = "Inverter/LCD control — monitoring only";
    if (stale) detail += " · last known (status stale)";
    if (pendingText) detail += ` · ${pendingText}`;
    return {
      code: "local", value: "Local", detail,
      tone: pending ? "warning" : "neutral",
      ownership: "locked", state: "local", pending, rawState: stateName,
    };
  }
  return {
    code: "blocked", value: "Blocked",
    detail: appendDetail(`Blocked — ${info.label || stateName}`, pendingText),
    tone: "danger", ownership: "offline", state: "blocked",
    pending, rawState: stateName,
  };
}

function pendingOperatingModeChange(controller) {
  const active = activeProfile(controller);
  const automatic = Boolean(state.profileDraftDirty && state.profileDraft &&
    Number(state.profileDraft.mode) !== Number(active?.mode));
  const manualPending = String(manualRuntime().manualState.pendingSummary || "");
  const manualModePending = /operating mode/i.test(manualPending) &&
    !/^no pending changes$/i.test(manualPending.trim());
  return automatic || manualModePending;
}

function operatingModeSummary(controller) {
  const selected = selectedModeForOverview(controller);
  const mode = selected.actual;
  const {manualState} = manualRuntime();
  const status = state.status || {};
  const linkTimeout = Boolean(status.persistent_timeout ||
    status.transient_timeout);
  const manualFresh = manualState.verifiedModeNumber !== null &&
    manualState.verifiedModeNumber !== undefined;
  const controllerPresent = Boolean(controller && (
    controller.contract || controller.execution || controller.configuration));
  const stale = Boolean(mode !== null && (linkTimeout ||
    (controllerPresent && !publicationIsFresh(controller) && !manualFresh)));
  if (mode === null) {
    return {
      value: "Unavailable",
      detail: stale
        ? "Last known operating mode unavailable — status stale"
        : "Authoritative operating mode unavailable",
      tone: "danger", state: "unavailable", mode: null, pending: false,
    };
  }
  const value = modeOperatorLabel(mode);
  const pending = pendingOperatingModeChange(controller);
  if (stale) {
    return {
      value, detail: "Last known — authoritative status stale",
      tone: "warning", state: "stale", mode, pending,
    };
  }
  if (pending) {
    return {
      value, detail: "Pending operating-mode change visible in Pending settings",
      tone: "warning", state: "pending", mode, pending: true,
    };
  }
  return {
    value, detail: "Verified from authoritative operating-mode readback",
    tone: "neutral", state: "verified", mode, pending: false,
  };
}

function emsRegulationSummary(controller, {configured = false} = {}) {
  const status = state.status || {};
  const execution = controller?.execution || {};
  const info = executionStateInfo(controller);
  const online = state.online === true && Boolean(controller);
  if (configured === false || status.configured === false) {
    return {
      value: "Unavailable", detail: "Automatic EMS not configured for this Viewer",
      tone: "neutral", state: "unavailable", rawState: info.state,
    };
  }
  if (!online) {
    const timeout = Boolean(status.persistent_timeout ||
      status.transient_timeout);
    return {
      value: "Unavailable",
      detail: timeout
        ? "EMS controller unreachable — regulation state unavailable"
        : "EMS controller offline — regulation state unavailable",
      tone: "danger", state: "unavailable", rawState: info.state,
    };
  }
  const rawState = info.state;
  if (rawState === "active_regulation") {
    const backendConfirmed = execution.active_regulation === true &&
      execution.regulation_confirmed === true;
    if (backendConfirmed) {
      if (info.regulationConfirmed) {
        return {
          value: "Active",
          detail: info.supervised
            ? "Supervised commissioning active · verified"
            : "Autonomous regulation active · verified",
          tone: "good", state: "active", rawState,
        };
      }
      return {
        value: "Active",
        detail: "Active regulation unconfirmed — fresh verification required",
        tone: "warning", state: "active-unconfirmed", rawState,
      };
    }
    return {
      value: "Transitional",
      detail: "Active regulation unconfirmed — fresh verification required",
      tone: "warning", state: "transitional", rawState,
    };
  }
  if (["starting", "activating", "restoring", "recovering"].includes(rawState)) {
    return {
      value: "Transitional", detail: `${info.label} — regulation not yet active`,
      tone: "warning", state: "transitional", rawState,
    };
  }
  if (rawState === "paused") {
    return {
      value: "Inactive",
      detail: "Paused — automatic regulation suspended; settings unchanged",
      tone: "warning", state: "inactive", rawState,
    };
  }
  if (rawState === "manual_ownership") {
    return {
      value: "Inactive", detail: "Manual control active — EMS writes stopped",
      tone: "neutral", state: "inactive", rawState,
    };
  }
  if (rawState === "communication_lost") {
    return {
      value: "Unavailable",
      detail: "Communication lost — autonomous writes stopped; recovery required",
      tone: "danger", state: "unavailable", rawState,
    };
  }
  if (["fault", "recovery_required", "blocked"].includes(rawState)) {
    return {
      value: "Unavailable",
      detail: `${info.label} — regulation blocked; recovery required`,
      tone: "danger", state: "unavailable", rawState,
    };
  }
  const detail = execution.configured === false
    ? "Monitoring — autonomous execution not commissioned"
    : execution.enabled === false
      ? "Monitoring — autonomous execution disabled"
      : "Monitoring — not regulating";
  return {
    value: "Inactive", detail, tone: "neutral",
    state: "inactive", rawState,
  };
}

function emsServiceDetail(controller) {
  const status = state.status || {};
  const configured = Boolean(status.configured ??
    state.controlEnvelope?.configured ?? false);
  if (!configured) return "EMS service: not configured for this Viewer";
  const online = state.online === true && Boolean(controller);
  const service = status.service_status || (online ? "online" : "offline");
  const endpoint = status.endpoint?.address
    ? `${status.endpoint.address}:${status.endpoint.port ?? "—"}`
    : "endpoint unavailable";
  const publication = publicationFor(controller);
  const publicationText = publication
    ? `status ${publication.fresh === true ? "fresh" : "stale"} · ` +
      `evaluated ${fmtTime(publication.evaluated_at)}`
    : "status publication unavailable";
  const communication = controller?.communication || {};
  const communicationText = communication.state
    ? ` · communication ${communication.state}` : "";
  return `EMS service ${service} · ${endpoint}${communicationText} · ${publicationText}`;
}

function pendingAutomaticChanges(active) {
  if (!state.profileDraftDirty || !state.profileDraft || !active) return [];
  return PROFILE_FIELDS.filter(key => {
    const draft = state.profileDraft[key];
    if (String(draft ?? "").trim() === "") return true;
    const numeric = Number(draft);
    return Number.isFinite(numeric)
      ? numeric !== Number(active[key]) : String(draft) !== String(active[key]);
  });
}

function pendingReferenceInfo(controller) {
  const execution = controller?.execution || {};
  const active = activeProfile(controller);
  const {desired} = configValues();
  const fields = Array.isArray(execution.pending_reference_change_fields)
    ? execution.pending_reference_change_fields
    : active
      ? PROFILE_FIELDS.filter(key => Number(active[key]) !== Number(desired[key]))
      : [];
  return {
    pending: Boolean(execution.pending_reference_change) || fields.length > 0,
    fields,
  };
}

function overviewPending(controller) {
  const {manualState} = manualRuntime();
  const execution = controller?.execution || {};
  const active = activeProfile(controller);
  const parts = [];
  const automaticChanges = pendingAutomaticChanges(active);
  if (state.profileDraftDirty && automaticChanges.length) {
    parts.push("Automatic draft " + automaticChanges.map(key => {
      const draftValue = state.profileDraft[key];
      const displayDraft = draftValue === null || draftValue === undefined ||
        draftValue === "" ? "—" : draftValue;
      return `${PROFILE_LABELS[key]} ${profileFieldValueText(key, active?.[key])} → ` +
        `${profileFieldValueText(key, displayDraft)}`;
    }).join(", ") + " (not applied)");
  } else if (state.profileDraftDirty && state.profileDraft) {
    parts.push("Automatic draft edited (no difference from applied profile)");
  }
  const pendingReference = Boolean(execution.pending_reference_change) ||
    (Array.isArray(execution.pending_reference_change_fields) &&
      execution.pending_reference_change_fields.length > 0);
  if (pendingReference) {
    const fields = Array.isArray(execution.pending_reference_change_fields)
      ? execution.pending_reference_change_fields
      : PROFILE_FIELDS.filter(key => active && execution.desired &&
        Number(execution.desired[key]) !== Number(active[key]));
    parts.push("Stored reference change pending activation (" +
      `${fields.map(key => PROFILE_LABELS[key] || key).join(", ") || "values"})`);
  }
  const manualPending = String(manualState.pendingSummary || "").trim();
  if (manualPending && !/^No pending changes$/i.test(manualPending)) {
    parts.push(`Manual draft: ${manualPending}`);
  }
  if (!parts.length) return {label: "None", detail: "No pending changes."};
  return {label: parts.join(" · "),
    detail: "Explicit review and confirmation are required before any write."};
}

function overviewRestoration(controller) {
  const execution = controller?.execution || {};
  const preview = restorationPreview(controller);
  const required = execution.restoration_required === true;
  const verified = execution.restoration_verified === true;
  const originalPresent = execution.original_snapshot?.present === true;
  if (!controller || state.online === false) {
    return {
      label: "Restoration unavailable — controller offline",
      detail: "Controller status is required before making a restoration claim.",
      state: "unavailable", tone: "warning",
    };
  }
  if (preview?.available && preview.destination) {
    const dest = preview.destination;
    const destination = `${modeOperatorLabel(dest.mode)} · ` +
      `Grid power target ${fmtValue(dest.gdes_w, "W")} · ` +
      `Battery minimum ${fmtValue(dest.blo_w, "W")} · ` +
      `Maximum battery charging power ${fmtValue(dest.bup_w, "W")}`;
    const statusText = required
      ? (verified ? "verified" : "required — not verified")
      : (verified ? "verified — no outstanding obligation" : "available");
    const steps = preview.steps?.length ?? preview.step_count ?? 0;
    const detail = [
      `${steps} restoration step(s)`,
      `Command timeout ${timeoutFieldText(dest.timeout_s ?? "—")} · ` +
        `Timeout action ${dest.timeout_action ?? "—"}`,
      preview.original_snapshot_digest ? `digest ${String(preview.original_snapshot_digest).slice(0, 12)}` : null,
    ].filter(Boolean).join(" · ");
    return {
      label: `Restoration ${statusText} · ${destination}`,
      detail,
      state: required ? (verified ? "verified" : "required") : (verified ? "verified" : "available"),
      tone: required && !verified ? "warning" : verified ? "good" : "neutral",
    };
  }
  if (required) {
    return {
      label: "Restoration required — destination unavailable/unverified",
      detail: originalPresent
        ? "Original restoration snapshot is captured; destination preview is unavailable."
        : "Restoration obligation is present; original snapshot destination is unavailable.",
      state: "required", tone: "warning",
    };
  }
  if (verified) {
    return {
      label: "Restoration verified — no outstanding obligation",
      detail: "Original destination has been verified.", state: "verified", tone: "good",
    };
  }
  if (execution.restoration_required === false) {
    return {
      label: "Restoration not required", detail: "Controller reports no restoration obligation.",
      state: "none", tone: "neutral",
    };
  }
  return {
    label: "Restoration state unavailable",
    detail: "Controller did not report restoration_required or a restoration destination.",
    state: "unavailable", tone: "warning",
  };
}

function overviewApplied(controller) {
  const {manualState} = manualRuntime();
  const execution = controller?.execution || {};
  const profile = appliedProfileForOverview(controller);
  if (profile.mode !== null && profile.mode !== undefined) {
    const timeout = profile.timeout_s ?? "—";
    const action = profile.timeout_action ?? "—";
    return {
      label: profilePlainSummary(profile),
      detail: `Verified readback${execution.regulation_confirmed
        ? " · external EMS active regulation"
        : ""} · Command timeout ${timeoutFieldText(timeout)} · Timeout action ${action}`,
    };
  }
  return {
    label: manualState.verifiedMode || "Current applied settings unavailable",
    detail: "No verified applied settings reported",
  };
}

function overviewMode(controller) {
  const mode = actualModeForOverview(controller);
  return mode === null
    ? "Operating mode unavailable"
    : `${modeDisplayName(mode)} (${mode})`;
}

function operatorLiveValues() {
  const {payload, manual} = manualRuntime();
  const values = {...(manual.live?.values || {})};
  const metrics = payload?.live?.metrics || {};
  const normalized = payload?.live?.normalized || manual.live?.normalized || {};
  for (const [key, value] of Object.entries(metrics)) {
    if ((values[key] === undefined || values[key] === null) && value !== undefined)
      values[key] = value;
  }
  for (const [key, item] of Object.entries(normalized)) {
    if ((values[key] === undefined || values[key] === null) &&
        item && typeof item === "object" && item.value !== undefined)
      values[key] = item.value;
  }
  const battery = Number(values.battery_power_w);
  if ((values.battery_charge_power_w === undefined || values.battery_charge_power_w === null) &&
      Number.isFinite(battery)) values.battery_charge_power_w = Math.max(0, battery);
  if ((values.battery_discharge_power_w === undefined || values.battery_discharge_power_w === null) &&
      Number.isFinite(battery)) values.battery_discharge_power_w = Math.max(0, -battery);
  return values;
}

function operatorDeviceOnline() {
  const raw = String(document.getElementById("device-state")?.textContent || "").trim();
  if (/communication error|offline|no fresh response/i.test(raw)) return "Offline";
  if (state.online === true && manualRuntime().payload?.device_id) return "Online";
  if (/pause/i.test(raw)) return "Paused";
  if (/online/i.test(raw)) return "Online";
  return state.online === true ? "Online" : "Offline";
}

function operatorWarnings(controller) {
  const warnings = [];
  const storageSummary = document.getElementById("settings-summary");
  if (/storage warning/i.test(String(storageSummary?.textContent || ""))) {
    const detail = storageSummary?.title || "Storage needs attention.";
    warnings.push({
      key: "storage", tone: "warning", title: "Storage warning",
      meaning: "Storage needs attention — open Settings for details.",
      detail,
    });
  }
  const quality = document.getElementById("quality-state");
  if (/provisional/i.test(String(quality?.textContent || ""))) {
    const detail = quality?.title || "Some measurement semantics are provisional.";
    warnings.push({
      key: "quality", tone: "warning", title: "Quality: Provisional",
      meaning: "Some measurements are provisional; values are shown as stored.",
      detail,
    });
  }
  const execution = controller?.execution || {};
  const status = state.status || {};
  const configured = Boolean(status.configured ??
    state.controlEnvelope?.configured ?? false);
  if (status.persistent_timeout) {
    warnings.push({
      key: "ems-controller-unreachable", tone: "danger",
      title: "EMS controller unreachable",
      meaning: "Authoritative EMS status is unavailable; mutating EMS controls are blocked.",
      detail: `Last successful status ${fmtTime(status.last_success_at)}` +
        (status.error?.message ? ` · ${status.error.message}` : ""),
    });
  } else if (status.transient_timeout) {
    warnings.push({
      key: "ems-controller-timeout", tone: "warning",
      title: "EMS controller status timeout",
      meaning: "Authoritative EMS status is temporarily delayed; mutating EMS controls are blocked.",
      detail: `Last successful status ${fmtTime(status.last_success_at)}` +
        (status.error?.message ? ` · ${status.error.message}` : ""),
    });
  } else if (state.online === false && configured) {
    warnings.push({
      key: "ems-controller-offline", tone: "danger",
      title: "EMS controller offline",
      meaning: "EMS service is unavailable; EMS regulation cannot be confirmed.",
      detail: status.error?.message || "Controller unreachable",
    });
  }
  const communication = controller?.communication || {};
  const communicationState = String(communication.state || "").toLowerCase();
  if (communicationState && !["online", "ok", "healthy"].includes(communicationState)) {
    warnings.push({
      key: "ems-communication-state",
      tone: ["offline", "lost", "failed", "error"].some(item =>
        communicationState.includes(item)) ? "danger" : "warning",
      title: "EMS controller communication issue",
      meaning: `EMS controller communication is ${communication.state}.`,
      detail: communication.last_error_message ||
        `Consecutive failures: ${communication.consecutive_failures ?? "—"}`,
    });
  } else if (communication.last_error_message) {
    warnings.push({
      key: "ems-communication-error", tone: "warning",
      title: "EMS communication error",
      meaning: "The EMS controller reported a communication error.",
      detail: communication.last_error_message,
    });
  }
  if (execution.state === "communication_lost") {
    warnings.push({
      key: "ems-communication-lost", tone: "danger",
      title: "EMS communication lost",
      meaning: "Autonomous EMS writes are stopped; recovery is required.",
      detail: execution.reason || "Communication with the inverter was lost.",
    });
  }
  if (execution.recovery_required && !execution.restoration_failed) {
    warnings.push({
      key: "ems-recovery-required", tone: "danger", title: "Recovery required",
      meaning: "EMS control is blocked until recovery or reconciliation completes.",
      detail: execution.reason || "Review Details / Diagnostics before further control.",
    });
  }
  if (execution.state === "fault") {
    warnings.push({
      key: "ems-fault", tone: "danger", title: "EMS controller fault",
      meaning: "EMS regulation is blocked by a controller fault.",
      detail: execution.reason || "Inspect controller status before further control.",
    });
  }
  if (controller && state.online === true) {
    const info = executionStateInfo(controller);
    if (info.activeUnconfirmed) {
      warnings.push({
        key: "ems-regulation-unconfirmed", tone: "warning",
        title: "EMS regulation unconfirmed",
        meaning: "Backend reports active regulation but confirmation prerequisites are incomplete.",
        detail: info.readinessBlockers.length
          ? info.readinessBlockers.join(", ")
          : "Fresh authoritative verification is required.",
      });
    }
  }
  if (execution.unresolved_write) {
    warnings.push({
      key: "unresolved-write", tone: "danger", title: "Unresolved write",
      meaning: "A physical write needs read-only reconciliation before further control.",
      detail: "No automatic retry; reconcile or restore through the controller.",
    });
  }
  if (execution.restoration_failed) {
    warnings.push({
      key: "restoration-failed", tone: "danger", title: "Restoration failed",
      meaning: "The original restoration was not verified; review Details / Diagnostics.",
      detail: "No automatic physical restoration is attempted.",
    });
  }
  return warnings;
}

function renderOperatorWarnings(controller) {
  const host = state.elements?.operatorWarnings;
  if (!host) return;
  host.replaceChildren();
  const warnings = operatorWarnings(controller);
  host.hidden = warnings.length === 0;
  host.dataset.warningCount = String(warnings.length);
  for (const item of warnings) {
    const node = el("details", {
      className: "operator-warning-item", dataset: {
        warning: item.key, liveWarning: "true",
      },
      title: item.detail || item.meaning,
    });
    applyMessageSeverity(node, item.tone === "danger" ? "error" : "warning");
    const summary = el("summary", {});
    summary.append(el("strong", {}, item.title),
      el("span", {className: "operator-warning-meaning"}, item.meaning));
    node.append(summary, el("p", {className: "operator-warning-detail"}, item.detail || item.meaning));
    bindExpandable(node, `inverter-control:warning:${item.key}`, {defaultOpen: false});
    host.append(node);
  }
}

function updateOverviewLive() {
  const {manual} = manualRuntime();
  const values = operatorLiveValues();
  const specs = [
    ["pv_power_w", "W"],
    ["pcc_total_w", "W"],
    ["battery_power_w", "W"],
    ["load_active_power_total_w", "W"],
    ["battery_soc_pct", "%"],
    ["battery_charge_power_w", "W"],
    ["battery_discharge_power_w", "W"],
  ];
  for (const [key, unit] of specs) {
    const node = state.liveNodes.get(key);
    if (!node) continue;
    const raw = values[key];
    const numeric = raw !== null && raw !== undefined &&
      Number.isFinite(Number(raw));
    if (key === "battery_power_w" && numeric) {
      const battery = Number(raw);
      node.textContent = fmtValue(battery);
      node.title = battery > 0 ? "Battery active power · charging"
        : battery < 0 ? "Battery active power · discharging"
        : "Battery active power · idle";
    } else {
      node.textContent = numeric ? fmtValue(Number(raw)) : "—";
      node.removeAttribute("title");
    }
    node.classList.toggle("unavailable", !numeric);
  }
  const stamp = state.elements?.liveStamp;
  if (stamp) {
    stamp.textContent = manual.live?.timestamp
      ? `Live · ${fmtTime(manual.live.timestamp)}` : "Live measurements";
  }
}

function renderOverview() {
  const e = state.elements;
  if (!e?.overview) return;
  const controller = mergedController();
  const {manualState, payload} = manualRuntime();
  const ownership = overviewOwnership(controller);
  const configuredNow = Boolean(state.status?.configured ??
    state.controlEnvelope?.configured ?? false);
  const staleControls = controlsAreStale();
  const controlSummary = authoritativeControlMode(controller, {
    configured: configuredNow, staleControls,
  });
  const operatingSummary = operatingModeSummary(controller);
  const regulationSummary = emsRegulationSummary(controller, {
    configured: configuredNow,
  });
  const controlBody = document.getElementById("control-body");
  if (controlBody) {
    controlBody.dataset.ownership = ownership.state;
    controlBody.dataset.emsConfigured = String(configuredNow);
    const modeInfo = controlModeInfo(controller, {configured: configuredNow});
    controlBody.dataset.controlMode = modeInfo.selected;
    controlBody.dataset.controlModeClean = String(modeInfo.cleanLocal);
  }
  const applied = overviewApplied(controller);
  const pending = overviewPending(controller);
  const restoration = overviewRestoration(controller);
  const deviceName = String(payload?.device_name || payload?.device_id || "—").trim();
  if (e.deviceName) e.deviceName.textContent = deviceName || "—";
  if (e.deviceStatus) {
    const online = operatorDeviceOnline();
    e.deviceStatus.textContent = online;
    e.deviceStatus.dataset.state = online.toLowerCase();
  }
  if (e.controlMode) {
    e.controlMode.textContent = controlSummary.value;
    e.controlMode.dataset.controlMode = controlSummary.code;
    e.controlMode.dataset.ownership = controlSummary.ownership;
    e.controlMode.dataset.tone = controlSummary.tone;
    e.controlMode.title = controlSummary.detail;
  }
  if (e.controlModeDetail) {
    e.controlModeDetail.textContent = controlSummary.detail;
    e.controlModeDetail.dataset.tone = controlSummary.tone;
    e.controlModeDetail.dataset.pending = String(controlSummary.pending);
    e.controlModeDetail.title = controlSummary.detail;
  }
  if (e.controlModeCard) {
    e.controlModeCard.dataset.tone = controlSummary.tone;
    e.controlModeCard.dataset.pending = String(controlSummary.pending);
  }
  if (e.mode) {
    e.mode.textContent = operatingSummary.value;
    e.mode.dataset.mode = operatingSummary.mode === null ? "" :
      String(operatingSummary.mode);
    e.mode.dataset.tone = operatingSummary.tone;
    e.mode.title = operatingSummary.detail;
  }
  if (e.modeDetail) {
    e.modeDetail.textContent = operatingSummary.detail;
    e.modeDetail.dataset.tone = operatingSummary.tone;
    e.modeDetail.dataset.pending = String(operatingSummary.pending);
    e.modeDetail.title = operatingSummary.detail;
  }
  if (e.operatingModeCard) {
    e.operatingModeCard.dataset.tone = operatingSummary.tone;
    e.operatingModeCard.dataset.pending = String(operatingSummary.pending);
  }
  if (e.emsRegulation) {
    e.emsRegulation.textContent = regulationSummary.value;
    e.emsRegulation.dataset.regulation = regulationSummary.state;
    e.emsRegulation.dataset.tone = regulationSummary.tone;
    e.emsRegulation.title = regulationSummary.detail;
  }
  if (e.emsRegulationDetail) {
    e.emsRegulationDetail.textContent = regulationSummary.detail;
    e.emsRegulationDetail.dataset.tone = regulationSummary.tone;
    e.emsRegulationDetail.title = regulationSummary.detail;
  }
  if (e.emsRegulationCard) {
    e.emsRegulationCard.dataset.tone = regulationSummary.tone;
  }
  if (e.ownershipDetail) {
    e.ownershipDetail.textContent =
      `${emsServiceDetail(controller)} · ${ownership.detail || ownership.label}`;
    e.ownershipDetail.hidden = false;
  }
  if (e.restoration) {
    e.restoration.textContent = restoration.label;
    e.restoration.dataset.state = restoration.state || "unknown";
    e.restoration.dataset.tone = restoration.tone || "neutral";
    e.restoration.title = restoration.detail || restoration.label;
    const line = e.restoration.closest(".operator-restoration-line");
    if (line) line.dataset.tone = restoration.tone || "neutral";
  }
  if (e.restorationDetail) {
    e.restorationDetail.textContent = restoration.detail || "";
    e.restorationDetail.hidden = !restoration.detail;
  }
  if (e.applied) {
    e.applied.textContent = applied.label;
    e.applied.title = applied.detail || applied.label;
  }
  if (e.appliedDetail) {
    e.appliedDetail.textContent = applied.detail || "";
    e.appliedDetail.hidden = !applied.detail;
  }
  if (e.storedTarget) {
    e.storedTarget.textContent = storedTargetForOverview(controller);
    e.storedTarget.title = "Stored EMS reference target; separate from verified current " +
      "settings and pending manual/EMS changes.";
  }
  if (e.pending) {
    e.pending.textContent = pending.label;
    e.pending.dataset.pending = String(pending.label !== "None");
    e.pending.title = pending.detail || "";
    e.pending.hidden = false;
    applyMessageSeverity(e.pending, pending.label === "None" ? "info" : "pending");
  }
  if (e.pendingDetail) {
    e.pendingDetail.textContent = pending.label === "None"
      ? "None — no unapplied manual or EMS settings"
      : (pending.detail || "Not applied until explicitly confirmed");
  }
  updateOverviewLive();
  renderOperatorWarnings(controller);
  if (e.feedback) {
    const configured = Boolean(state.status?.configured ??
      state.controlEnvelope?.configured ?? false);
    const manualMessage = controlSummary.code === "manual"
      ? (manualState.message || "") : "";
    const text = state.feedback.text || state.message ||
      (configured && state.error ? state.error : "") ||
      manualMessage;
    const tone = state.feedback.tone ||
      (state.error ? "error" :
        (state.actionBusy || state.profileBusy || state.reconciling ? "pending" :
          (state.message ? "success" : "info")));
    e.feedback.textContent = text || "";
    applyMessageSeverity(e.feedback, tone);
    e.feedback.hidden = !text;
  }
  const ownershipTag = e.overview.querySelector("[data-unified-ownership]");
  if (ownershipTag) ownershipTag.dataset.ownership = ownership.state;
}

function syncProfileDraft(controller) {
  const active = activeProfile(controller) ||
    controller?.configuration?.desired || null;
  if (!active) return;
  if (!state.profileDraft || !state.profileDraftDirty) {
    const next = {};
    for (const key of PROFILE_FIELDS)
      next[key] = String(active[key] ?? "");
    state.profileDraft = next;
  }
}

function setInputValue(input, value) {
  if (!input) return;
  const next = value === null || value === undefined ? "" : String(value);
  if (input.value !== next) input.value = next;
}

function updateProfileSelects() {
  const select = state.elements?.profileSelect;
  if (!select) return;
  const profiles = Array.isArray(state.profiles) ? state.profiles : [];
  const signature = JSON.stringify(profiles.map(item =>
    [item.name, item.label, item.digest]));
  if (state.profileSelectSignature !== signature) {
    const selected = state.profileSelectValue || select.value || "";
    select.replaceChildren();
    if (!profiles.length) {
      const option = el("option", {value: ""}, "No saved profiles");
      option.disabled = true;
      option.selected = true;
      select.append(option);
    } else {
      for (const profile of profiles) {
        const option = el("option", {value: profile.name},
          profile.label && profile.label !== profile.name
            ? `${profile.label} (${profile.name})` : profile.name);
        select.append(option);
      }
      if (profiles.some(item => item.name === selected))
        select.value = selected;
    }
    state.profileSelectSignature = signature;
  }
  state.profileSelectValue = select.value;
  const hasSelection = Boolean(select.value && profiles.some(
    item => item.name === select.value));
  if (state.elements.profileLoad) {
    state.elements.profileLoad.disabled = !hasSelection || state.profileBusy;
    state.elements.profileLoad.title = state.profileBusy
      ? "Profile operation in progress."
      : (!hasSelection
        ? "Select a saved named profile before loading it into the draft."
        : "Load the selected named profile into the draft without activating it.");
  }
  if (state.elements.profileDelete) {
    state.elements.profileDelete.disabled = !hasSelection || state.profileBusy;
    state.elements.profileDelete.title = state.profileBusy
      ? "Profile operation in progress."
      : (!hasSelection
        ? "Select a saved named profile to delete."
        : "Delete the selected named profile without changing the active or stored reference.");
  }
}

function renderProfileEditor() {
  const e = state.elements;
  const editor = e?.profileEditor;
  if (!editor) return;
  const configured = Boolean(state.status?.configured ??
    state.controlEnvelope?.configured ?? false);
  const controller = mergedController();
  const legacy = !hasActiveProfileContract(controller);
  const pendingReference = pendingReferenceInfo(controller);
  const show = configured && !legacy &&
    Boolean(state.profileEditorOpen || state.profileDraftDirty || pendingReference.pending);
  if (e.editToggle) {
    e.editToggle.disabled = !configured || legacy;
    e.editToggle.hidden = !configured || legacy;
    e.editToggle.textContent = state.profileEditorOpen ? "Done editing" : "Edit profile";
    e.editToggle.setAttribute("aria-expanded", String(show));
  }
  editor.hidden = !show;
  const settings = e.emsSettings;
  if (settings) settings.hidden = !(show || pendingReference.pending || legacy);
  const namedRow = editor.querySelector(".unified-profiles-row");
  if (namedRow) namedRow.hidden = !show;
  if (!show) {
    updateOverviewLive();
    return;
  }
  syncProfileDraft(controller);
  const bounds = state.unified?.configuration?.editable_bounds ||
    state.configuration?.configuration?.editable_bounds || DEFAULT_BOUNDS;
  const draft = state.profileDraft || {};
  const editable = !state.profileBusy;
  for (const key of ["gdes_w", "blo_w", "bup_w"]) {
    const input = e[`profile_${key}`];
    if (!input) continue;
    const bound = bounds[key];
    if (bound) {
      input.min = String(bound.min);
      input.max = String(bound.max);
      input.title = `${PROFILE_LABELS[key]} reviewed bounds ` +
        `${bound.min}..${bound.max} ${bound.unit || "W"}`;
    }
    setInputValue(input, draft[key] ?? "");
    input.disabled = !editable;
  }
  for (const [key, input] of [
    ["mode", e.profile_mode], ["timeout_s", e.profile_timeout],
    ["timeout_action", e.profile_action],
  ]) {
    if (input) {
      setInputValue(input, draft[key] ?? (key === "mode" ? "3" : "0"));
      input.disabled = true;
    }
  }
  updateProfileSelects();
  const availability = profileApplyAvailability();
  if (e.profileAvailability) {
    e.profileAvailability.textContent = availability.available
      ? "Ready: review shows exact change, write impact and restoration before confirmation."
      : `Unavailable: ${availability.reason}`;
    e.profileAvailability.dataset.tone = availability.available ? "good" : "warning";
  }
  if (e.profileReview) {
    e.profileReview.disabled = !availability.available || state.profileBusy;
    e.profileReview.title = availability.reason;
    e.profileReview.textContent = state.profileBusy ? "Reviewing…" : "Review & apply";
  }
  if (e.profileReset) {
    const resetDisabled = Boolean(state.profileBusy ||
      (!state.profileDraftDirty && sameProfile(draft,
        activeProfile(controller) || {})));
    e.profileReset.disabled = resetDisabled;
    e.profileReset.title = resetDisabled
      ? (state.profileBusy
        ? "Profile operation in progress."
        : "Draft already matches the active applied profile — nothing to reset.")
      : "Reset the draft to the active applied profile.";
  }
  if (e.profileSave) {
    const saveValidation = namedProfileValidation();
    const saveDisabled = Boolean(state.profileBusy || !saveValidation.valid);
    e.profileSave.disabled = saveDisabled;
    e.profileSave.title = saveDisabled
      ? (state.profileBusy
        ? "Profile operation in progress."
        : saveValidation.error)
      : "Save the named profile without activation or inverter writes.";
    e.profileSave.textContent = state.profileBusy ? "Saving…" : "Save profile";
  }
  const active = activeProfile(controller);
  if (e.profileActiveSummary) {
    e.profileActiveSummary.textContent = active
      ? `Applied: ${formatProfile(active, {short: true})}` : "Applied profile unavailable";
  }
  if (e.profileDraftSummary) {
    const changes = pendingAutomaticChanges(active);
    e.profileDraftSummary.textContent = state.profileDraftDirty && changes.length
      ? `Pending draft: ${changes.map(key =>
        `${PROFILE_LABELS[key]} ${profileFieldValueText(key, active?.[key])} → ` +
        `${profileFieldValueText(key, state.profileDraft[key])}`).join(", ")}`
      : state.profileDraftDirty
        ? "Pending draft: edited (no difference from applied)"
        : "Draft matches applied profile";
  }
}

function closeProfileModal() {
  if (state.profileModal.busy) return;
  state.profileModal = {open: false, busy: false, preview: null, error: ""};
  if (state.elements?.profileModal) state.elements.profileModal.hidden = true;
}

function renderProfileModal() {
  const modal = state.elements?.profileModal;
  const host = state.elements?.profileModalBody;
  if (!modal || !host) return;
  const modalState = state.profileModal;
  modal.hidden = !modalState.open;
  if (!modalState.open) return;
  host.replaceChildren();
  const preview = modalState.preview;
  if (modalState.error) {
    host.append(el("p", {className: "control-transfer-error", role: "alert"},
      modalState.error));
  }
  if (!preview) {
    if (!modalState.error)
      host.append(el("p", {className: "control-note"},
        "Requesting read-only profile preview…"));
  } else {
    const active = preview.active_profile || {};
    const target = preview.target_profile || {};
    host.append(el("p", {className: "control-note"},
      "Applied active profile → target profile. Review the changed values " +
      "below; nothing is transmitted until you confirm."));
    const table = el("div", {
      className: "control-transfer-table control-modal-table", role: "table",
      "aria-label": "Applied active profile versus target profile",
    });
    const caption = el("div", {
      className: "control-modal-table-title", role: "caption",
    }, "Current settings vs profile destination");
    table.append(caption);
    const head = el("div", {
      className: "control-transfer-row control-transfer-head", role: "row",
    });
    for (const label of ["Setting", "Applied active", "Target"])
      head.append(el("span", {role: "columnheader"}, label));
    table.append(head);
    for (const key of PROFILE_FIELDS) {
      const changed = Number(active[key]) !== Number(target[key]);
      const row = el("div", {
        className: "control-transfer-row" + (changed ? " is-changed" : ""),
        role: "row", dataset: {field: key},
      });
      row.append(
        el("span", {className: "control-transfer-label"}, PROFILE_LABELS[key]),
        el("strong", {role: "cell"},
          profileFieldValueText(key, active[key])),
        el("strong", {
          className: changed ? "control-transfer-changed" : "", role: "cell",
        }, profileFieldValueText(key, target[key])));
      table.append(row);
    }
    host.append(table);
    const impact = preview.write_impact || {};
    const writes = Number(impact.physical_writes_required || 0);
    const restore = preview.restoration_preview || {};
    const destination = restore.destination
      ? formatDestinationProfile(restore.destination)
      : "captured original snapshot";
    const impactList = el("ul", {className: "unified-impact-list"});
    impactList.append(
      el("li", {}, writes > 0
        ? `${writes} change-only schedule write required`
        : "No physical write required (no changes)"),
      el("li", {}, impact.change_only === false
        ? "Change-only write behavior not confirmed"
        : "Change-only write (no full-profile overwrite)"),
      el("li", {}, impact.manual_takeover_required
        ? "Manual takeover required" : "No manual takeover required"),
      el("li", {}, impact.operating_mode_change_required
        ? "Operating mode change required" : "No operating mode change required"),
      el("li", {}, impact.intermediate_restore_required
        ? "Intermediate restore required" : "No intermediate restore required"),
      el("li", {}, impact.continues_automatic_regulation === false
        ? "Automatic regulation does not continue"
        : "Automatic regulation continues while applying in place"),
      el("li", {}, `Restoration obligation preserved · destination ${destination}`),
    );
    host.append(impactList);
    if (Array.isArray(preview.blockers) && preview.blockers.length) {
      const blockers = el("p", {className: "control-transfer-error", role: "alert"},
        `Blocked: ${preview.blockers.join(", ")}` +
        (preview.blocker_reason?.message
          ? ` — ${preview.blocker_reason.message}` : ""));
      host.append(blockers);
    }
    const technical = el("details", {
      className: "control-modal-technical",
      id: "unified-profile-apply-technical",
    });
    technical.append(el("summary", {},
      "Technical details — preview digest and write management"));
    const technicalBody = el("div", {
      className: "control-modal-technical-body",
    });
    technicalBody.append(el("p", {className: "control-modal-technical-line"},
      `Preview contract: ${preview.contract || "ems_controller_profile_preview_v1"}`));
    technicalBody.append(el("p", {className: "control-modal-technical-line"},
      `Raw active fields: ${rawProfileFieldsText(active)}`));
    technicalBody.append(el("p", {className: "control-modal-technical-line"},
      `Raw target fields: ${rawProfileFieldsText(target)}`));
    if (preview.preview_digest) {
      technicalBody.append(el("p", {
        className: "control-modal-technical-line",
        id: "unified-profile-apply-digest",
      }, `Preview digest: ${preview.preview_digest}`));
    }
    if (impact.write_management) {
      const wm = impact.write_management;
      technicalBody.append(el("p", {className: "control-modal-technical-line"},
        `Write management: ${wm.mode || "—"} · normal window ` +
        `${fmtValue(wm.normal_writes_in_window)}/${fmtValue(wm.max_normal_writes_per_window)} · ` +
        `normal headroom ${fmtValue(wm.normal_write_headroom)} · restore reserve ` +
        `${fmtValue(wm.restoration_write_reserve)} · restoration writes bypass normal window: ` +
        `${wm.restoration_writes_bypass_normal_window ? "yes" : "no"}`));
    }
    technical.append(technicalBody);
    host.append(technical);
    host.append(el("p", {className: "control-note"},
      preview.ready
        ? "Review complete. Confirm applies only the exact reviewed change set; " +
          "no automatic retry."
        : "Profile change is blocked until the listed reasons are resolved."));
  }
  const confirm = state.elements?.profileConfirm;
  const cancel = state.elements?.profileCancel;
  const close = state.elements?.profileModalClose;
  if (confirm) {
    const confirmDisabled = Boolean(!preview?.ready || modalState.busy ||
      modalState.error || state.profileBusy);
    confirm.disabled = confirmDisabled;
    const blockers = Array.isArray(preview?.blockers) && preview.blockers.length
      ? `Blocked: ${preview.blockers.join(", ")}`
      : (modalState.error || "Profile preview is not ready for confirmation");
    confirm.title = confirmDisabled
      ? (modalState.busy ? "Applying profile change." :
        (state.profileBusy ? "Profile operation in progress." : blockers))
      : "Confirm and apply the exact reviewed profile change set.";
    confirm.textContent = modalState.busy ? "Applying…" : "Apply profile change";
  }
  if (cancel) {
    cancel.disabled = Boolean(modalState.busy);
    cancel.title = modalState.busy
      ? "Profile apply in progress." : "Cancel profile review without changes.";
  }
  if (close) close.disabled = Boolean(modalState.busy);
  if (!modal.contains(document.activeElement)) {
    window.setTimeout(() => {
      if (!modal.hidden && !modal.contains(document.activeElement))
        focusControlModal(modal, "#unified-profile-apply-close");
    }, 0);
  }
}

function closeRestoreModal() {
  if (state.restoreModal.busy) return;
  state.restoreModal = {open: false, busy: false, error: ""};
  if (state.elements?.restoreModal) state.elements.restoreModal.hidden = true;
}

function openRestoreModal() {
  state.restoreModal = {open: true, busy: false, error: ""};
  renderRestoreModal();
}

function renderRestoreModal() {
  const modal = state.elements?.restoreModal;
  const host = state.elements?.restoreModalBody;
  if (!modal || !host) return;
  const modalState = state.restoreModal;
  modal.hidden = !modalState.open;
  if (!modalState.open) return;
  const controller = mergedController();
  const execution = controller?.execution || {};
  const preview = restorationPreview(controller);
  const manualSessionActive = Boolean(manualRuntime().session);
  const available = stopRestoreApplicability(controller, {manualSessionActive});
  host.replaceChildren();
  if (modalState.error) {
    host.append(el("p", {className: "control-transfer-error", role: "alert"},
      modalState.error));
  }
  const stale = controlsAreStale();
  host.append(el("p", {className: "control-note"},
    "Stop & Restore restores the exact captured original destination and stops " +
    "autonomous regulation. No automatic retry; the controller revalidates " +
    "authorization, ownership and the restoration snapshot live." +
    (stale
      ? " Displayed status is stale: emergency path remains available with live controller validation."
      : "")));
  if (!preview || !preview.available) {
    host.append(el("p", {className: "control-transfer-error", role: "alert"},
      "No captured restoration destination is available" +
      (preview?.reason
        ? ` (${String(preview.reason).replaceAll("_", " ")})` : "") + "."));
  } else {
    const dest = preview.destination || {};
    const current = preview.current_profile || {};
    host.append(el("p", {
      className: "unified-restore-destination-line",
      id: "unified-stop-restore-destination",
    }, `Confirm destination: ${formatDestinationProfile(dest)}`));
    host.append(el("p", {className: "control-note"},
      "Restoration destination (exact captured original snapshot):"));
    const table = el("div", {
      className: "control-transfer-table control-modal-table", role: "table",
      "aria-label": "Restoration destination settings",
    });
    const caption = el("div", {
      className: "control-modal-table-title", role: "caption",
    }, "Current settings vs captured restoration destination");
    table.append(caption);
    const head = el("div", {
      className: "control-transfer-row control-transfer-head", role: "row",
    });
    for (const label of ["Setting", "Current profile", "Restore destination"])
      head.append(el("span", {role: "columnheader"}, label));
    table.append(head);
    for (const key of PROFILE_FIELDS) {
      const differs = current[key] !== undefined &&
        Number(current[key]) !== Number(dest[key]);
      const row = el("div", {
        className: "control-transfer-row" + (differs ? " is-changed" : ""),
        role: "row", dataset: {field: key},
      });
      row.append(
        el("span", {className: "control-transfer-label"}, PROFILE_LABELS[key]),
        el("strong", {role: "cell"},
          profileFieldValueText(key, current[key])),
        el("strong", {
          className: differs ? "control-transfer-changed" : "", role: "cell",
        }, profileFieldValueText(key, dest[key])));
      table.append(row);
    }
    host.append(table);
    const steps = Array.isArray(preview.steps) ? preview.steps : [];
    const technical = el("details", {
      className: "control-modal-technical",
      id: "unified-stop-restore-technical",
    });
    technical.append(el("summary", {},
      "Technical details — ordered restoration steps and snapshot digest"));
    const technicalBody = el("div", {
      className: "control-modal-technical-body",
    });
    technicalBody.append(el("p", {className: "control-modal-technical-line"},
      `Raw destination fields: ${rawProfileFieldsText(dest)}`));
    if (preview.original_snapshot_digest) {
      technicalBody.append(el("p", {
        className: "control-modal-technical-line",
        id: "unified-stop-restore-digest",
      }, `Original snapshot digest: ${preview.original_snapshot_digest}`));
    }
    technicalBody.append(el("p", {className: "control-modal-technical-line"},
      `Ordered restoration steps (${steps.length}):`));
    if (steps.length) {
      const list = el("ol", {className: "unified-restore-steps"});
      for (const step of steps) {
        const words = Array.isArray(step.words) ? step.words.join(", ") : "—";
        const values = step.values && typeof step.values === "object"
          ? " · values " + Object.entries(step.values)
            .map(([key, value]) => `${key}=${value}`).join(", ")
          : "";
        list.append(el("li", {},
          `${step.kind || "step"} → ${step.target || "target"} · ` +
          `${step.register_hex || step.register_address || "—"} · words [${words}]${values}`));
      }
      technicalBody.append(list);
    } else {
      technicalBody.append(el("p", {className: "control-modal-technical-line"},
        "No differing restoration steps are required; destination matches the captured original."));
    }
    technical.append(technicalBody);
    host.append(technical);
  }
  const confirm = state.elements?.restoreConfirm;
  const cancel = state.elements?.restoreCancel;
  const close = state.elements?.restoreModalClose;
  if (confirm) {
    const confirmDisabled = Boolean(
      !available.available || modalState.busy || state.actionBusy || state.reconciling);
    confirm.disabled = confirmDisabled;
    confirm.title = available.available
      ? "Confirm Stop & Restore with live controller validation"
      : available.reason;
    confirm.textContent = modalState.busy ? "Stopping & restoring…" : "Confirm Stop & Restore";
  }
  if (cancel) {
    cancel.disabled = Boolean(modalState.busy);
    cancel.title = modalState.busy
      ? "Stop & Restore in progress." : "Cancel Stop & Restore without changes.";
  }
  if (close) close.disabled = Boolean(modalState.busy);
  if (!modal.contains(document.activeElement)) {
    window.setTimeout(() => {
      if (!modal.hidden && !modal.contains(document.activeElement))
        focusControlModal(modal, "#unified-stop-restore-cancel");
    }, 0);
  }
}

async function reviewProfileApply() {
  if (state.profileBusy || state.actionBusy) return;
  const availability = profileApplyAvailability();
  if (!availability.available) {
    setFeedback("danger", availability.reason);
    renderOverview();
    return;
  }
  const controller = mergedController();
  const active = activeProfile(controller);
  const validation = validateProfileDraft();
  if (!active || !validation.valid) {
    setFeedback("danger", validation.error || "Active profile unavailable");
    renderOverview();
    return;
  }
  state.profileBusy = true;
  state.profilePreview = null;
  state.profileModal = {open: true, busy: false, preview: null, error: ""};
  setFeedback("pending", "Requesting read-only profile preview…");
  renderProfileEditor();
  renderOverview();
  renderProfileModal();
  try {
    const preview = await emsControllerAction("preview-profile", {
      profile: {...validation.values},
      expected_active: {...active},
    }, state.deviceId);
    if (!preview || typeof preview !== "object") {
      throw new Error("Profile preview response was invalid");
    }
    const refused = preview.request_status &&
      preview.request_status !== "success";
    state.profilePreview = preview;
    state.profileModal = {
      open: true, busy: false, preview,
      error: refused ? (preview.message || "Profile preview was refused") : "",
    };
    if (refused || !preview.ready) {
      setFeedback("warning", preview.message ||
        "Profile change preview has blockers; review before applying.");
    } else {
      setFeedback("info", "Profile change preview ready; confirm to apply the exact reviewed change.");
    }
  } catch (error) {
    const message = sanitizeMessage(error,
      "Profile preview could not be loaded. Please try again.");
    state.profileModal = {open: true, busy: false, preview: null, error: message};
    setFeedback("danger", message);
  } finally {
    state.profileBusy = false;
    renderProfileEditor();
    renderOverview();
    renderProfileModal();
  }
}

async function confirmProfileApply() {
  const preview = state.profileModal.preview || state.profilePreview;
  if (!preview || preview.ready !== true || state.profileModal.busy ||
      state.profileBusy || state.actionBusy) return;
  if (!preview.preview_digest || !preview.target_profile || !preview.active_profile) return;
  state.profileModal.busy = true;
  state.profileModal.error = "";
  renderProfileModal();
  try {
    const body = {
      profile: {...preview.target_profile},
      expected_active: {...preview.active_profile},
      preview_digest: preview.preview_digest,
      confirm: true,
    };
    if (state.loadedProfileName &&
        sameProfile(preview.target_profile, state.profileDraft || {}))
      body.profile_name = state.loadedProfileName;
    const result = await emsControllerAction(
      "apply-profile", body, state.deviceId);
    if (result?.request_status !== "success") {
      const blockers = Array.isArray(result?.blockers) && result.blockers.length
        ? ` (${result.blockers.join(", ")})` : "";
      throw new Error((result?.message || result?.error_category ||
        "Automatic profile apply was refused") + blockers);
    }
    state.profileModal = {open: false, busy: false, preview: null, error: ""};
    state.profilePreview = null;
    state.profileDraftDirty = false;
    state.profileDraft = null;
    state.loadedProfileName = null;
    state.message = result.message || "Automatic profile applied and verified";
    state.error = "";
    setFeedback("good", state.message);
  } catch (error) {
    const message = sanitizeMessage(error,
      "Automatic profile could not be applied. Review the settings and try again.");
    state.profileModal.busy = false;
    state.profileModal.error = message;
    setFeedback("danger", message);
  }
  state.profileModal.busy = false;
  renderProfileModal();
  if (!state.profileModal.open) {
    renderProfileEditor();
    renderOverview();
  } else {
    renderProfileEditor();
    renderOverview();
  }
  if (!state.profileModal.open) {
    try {
      await refreshStatus({force: true});
    } catch (error) {
      console.error(error);
    }
  }
}

async function saveNamedProfile() {
  if (state.profileBusy || state.actionBusy) return;
  const validation = namedProfileValidation();
  if (!validation.valid) {
    setFeedback("danger", validation.error);
    renderOverview();
    return;
  }
  state.profileBusy = true;
  setFeedback("pending", `Saving named profile ${validation.name}…`);
  renderProfileEditor();
  renderOverview();
  try {
    const body = {
      name: validation.name,
      label: String(state.elements.profileLabel?.value || "").trim() ||
        validation.name,
      desired: validation.values,
    };
    if (state.elements.profileOverwrite?.checked) body.overwrite = true;
    const result = await emsControllerProfileSave(body, state.deviceId);
    if (result?.saved === false) {
      throw new Error(result?.error?.message || "Named profile was not saved");
    }
    if (Array.isArray(result.profiles)) state.profiles = result.profiles;
    state.profilesLoaded = true;
    state.profileSelectValue = validation.name;
    state.loadedProfileName = validation.name;
    setFeedback("good",
      `Named profile ${validation.name} saved — no activation or inverter write was performed.`);
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
  } catch (error) {
    setFeedback("danger", sanitizeMessage(error,
      "Named profile could not be saved. Please try again."));
  } finally {
    state.profileBusy = false;
    renderProfileEditor();
    renderOverview();
  }
}

async function deleteSelectedProfile() {
  if (state.profileBusy || state.actionBusy) return;
  const name = state.elements.profileSelect?.value;
  if (!name) return;
  const confirmed = await requestControlConfirmation({
    title: `Delete named EMS profile “${name}”?`,
    actionLabel: "Delete profile",
    cancelLabel: "Keep profile",
    message: "This removes only the saved named profile. It never changes the " +
      "active or stored EMS reference and never writes the inverter.",
    tone: "danger",
    facts: [["Profile", name]],
    details: [
      "Action: delete named operating profile",
      `Profile name: ${name}`,
      "No activation and no inverter write is performed.",
    ],
  });
  if (!confirmed) return;
  state.profileBusy = true;
  setFeedback("pending", `Deleting named profile ${name}…`);
  renderProfileEditor();
  renderOverview();
  try {
    const result = await emsControllerProfileDelete(name, state.deviceId);
    if (Array.isArray(result.profiles)) state.profiles = result.profiles;
    if (state.loadedProfileName === name) state.loadedProfileName = null;
    state.profileSelectValue = "";
    setFeedback(result.deleted === false ? "info" : "good",
      result.deleted === false
        ? `Named profile ${name} was already absent.`
        : `Named profile ${name} deleted — no activation or inverter write was performed.`);
    window.dispatchEvent(new CustomEvent("ari:ems-controller-updated"));
  } catch (error) {
    setFeedback("danger", sanitizeMessage(error,
      "Named profile could not be deleted. Please try again."));
  } finally {
    state.profileBusy = false;
    renderProfileEditor();
    renderOverview();
  }
}

function loadSelectedProfile() {
  if (state.profileBusy) return;
  const name = state.elements.profileSelect?.value;
  const profile = state.profiles.find(item => item.name === name);
  if (!profile) return;
  const next = {};
  for (const key of PROFILE_FIELDS)
    next[key] = String(profile.desired?.[key] ?? "");
  state.profileDraft = next;
  state.profileDraftDirty = true;
  state.loadedProfileName = profile.name;
  if (state.elements.profileName)
    state.elements.profileName.value = profile.name;
  if (state.elements.profileLabel)
    state.elements.profileLabel.value = profile.label || profile.name;
  setFeedback("info", `Loaded named profile ${profile.name} into the draft — not ` +
    "activated; review & apply to change the inverter.");
  renderProfileEditor();
  renderOverview();
}

function resetProfileDraft() {
  if (state.profileBusy) return;
  state.profileDraftDirty = false;
  state.profileDraft = null;
  state.loadedProfileName = null;
  setFeedback("info", "Draft reset to the active applied profile.");
  renderProfileEditor();
  renderOverview();
}

function buildOverview() {
  const overview = el("section", {
    className: "unified-overview operator-summary-card", id: "control-unified-overview",
    "aria-label": "Control summary",
  });
  const header = el("header", {className: "operator-summary-header"});
  const identity = el("div", {className: "operator-identity"});
  identity.append(
    el("span", {className: "operator-eyebrow"}, "Inverter"),
    el("strong", {className: "operator-device-name", id: "unified-device-name"}, "—"),
    el("span", {className: "operator-status-pill", id: "unified-device-status"}, "—"));
  const summaryTools = el("div", {className: "operator-summary-tools", id: "operator-summary-tools"});
  header.append(identity, summaryTools);
  overview.append(header);

  const modeSummary = el("div", {className: "operator-mode-summary", id: "unified-mode-summary"});
  const summaryCard = (label, valueId, cardId, detailId, extraClass = "") => {
    const card = el("div", {
      className: `operator-mode-card ${extraClass}`.trim(), id: cardId,
      dataset: {tone: "neutral", pending: "false"},
    });
    card.append(el("span", {className: "operator-label"}, label));
    const value = el("strong", {
      className: "operator-mode-value", id: valueId,
      dataset: {tone: "neutral"},
    }, "—");
    const detail = el("span", {
      className: "operator-mode-detail", id: detailId,
      dataset: {tone: "neutral", pending: "false"},
    }, "—");
    card.append(value, detail);
    return {card, value, detail};
  };
  const controlCard = summaryCard("Control mode", "unified-ownership",
    "unified-control-mode-card", "unified-operation", "operator-control-mode");
  controlCard.value.dataset.ownership = "unknown";
  controlCard.value.dataset.controlMode = "";
  const operatingCard = summaryCard("Operating mode", "unified-mode",
    "unified-operating-mode-card", "unified-mode-detail", "operator-current-mode");
  operatingCard.value.dataset.mode = "";
  const regulationCard = summaryCard("EMS regulation", "unified-ems-regulation",
    "unified-ems-regulation-card", "unified-ems-regulation-detail",
    "operator-regulator-card");
  regulationCard.value.dataset.regulation = "";
  modeSummary.append(controlCard.card, operatingCard.card, regulationCard.card);
  overview.append(modeSummary);

  const profileRow = el("div", {className: "operator-profile-row operator-applied-settings"});
  const applied = el("strong", {className: "operator-applied-value", id: "unified-applied"}, "—");
  const appliedDetail = el("span", {id: "unified-applied-detail", hidden: "hidden"});
  const editToggle = el("button", {
    type: "button", className: "operator-edit-button", id: "unified-profile-edit-toggle",
    "aria-expanded": "false", "aria-controls": "unified-profile-editor",
    title: "Open the automatic Fixed Passive schedule editor",
  }, "Edit EMS settings");
  editToggle.addEventListener("click", () => {
    state.profileEditorOpen = !state.profileEditorOpen;
    renderProfileEditor();
    renderOverview();
    if (state.open) renderPanel();
    if (state.profileEditorOpen) {
      window.setTimeout(() => state.elements.profile_blo_w?.focus(), 0);
    }
  });
  const settingsTable = el("div", {
    className: "operator-settings-table", id: "unified-settings-table",
    role: "table", "aria-label": "Applied and desired settings",
  });
  profileRow.setAttribute("role", "row");
  const appliedRowLabel = el("span", {className: "operator-label",
    role: "rowheader"}, "Verified current settings");
  profileRow.append(appliedRowLabel, applied, appliedDetail, editToggle);

  const storedTargetRow = el("div", {
    className: "operator-profile-row operator-stored-target",
    id: "unified-stored-target-row",
  });
  const storedTarget = el("strong", {
    className: "operator-applied-value", id: "unified-stored-target",
    role: "cell",
  }, "—");
  const storedTargetDetail = el("span", {
    className: "operator-mode-detail", id: "unified-stored-target-detail",
  }, "Stored EMS reference — not verified applied settings");
  storedTargetRow.setAttribute("role", "row");
  storedTargetRow.append(
    el("span", {className: "operator-label", role: "rowheader"},
      "Stored EMS target"),
    storedTarget, storedTargetDetail);

  const pendingRow = el("div", {
    className: "operator-profile-row operator-pending-settings",
    id: "unified-pending-row",
  });
  const pending = el("strong", {
    className: "operator-pending operator-applied-value", id: "unified-pending",
    dataset: {pending: "false"}, role: "cell",
  }, "None");
  const pendingDetail = el("span", {
    className: "operator-mode-detail", id: "unified-pending-detail",
  }, "Pending settings are not applied until confirmed");
  pendingRow.setAttribute("role", "row");
  pendingRow.append(
    el("span", {className: "operator-label", role: "rowheader"},
      "Pending settings"),
    pending, pendingDetail);
  settingsTable.append(profileRow, storedTargetRow, pendingRow);
  overview.append(settingsTable);

  const liveRow = el("div", {className: "unified-live-row operator-live-row",
    id: "unified-live-measurements", "aria-label": "Live measurements"});
  const liveStamp = el("span", {className: "unified-live-stamp",
    id: "unified-live-stamp"}, "Live measurements");
  liveRow.append(liveStamp);
  for (const [key, label, unit] of [
    ["pv_power_w", "PV", "W"],
    ["pcc_total_w", "Grid", "W"],
    ["battery_power_w", "Battery", "W"],
    ["load_active_power_total_w", "Load", "W"],
    ["battery_soc_pct", "SOC", "%"],
    ["battery_charge_power_w", "Charge", "W"],
    ["battery_discharge_power_w", "Discharge", "W"],
  ]) {
    const item = el("span", {className: "unified-live-item",
      dataset: {unifiedLive: key}});
    item.append(el("span", {className: "unified-live-label"}, label));
    const value = el("strong", {className: "unified-live-value",
      id: `unified-live-${key}`}, "—");
    item.append(value);
    if (unit) item.append(el("span", {className: "unified-live-unit"}, unit));
    liveRow.append(item);
    state.liveNodes.set(key, value);
  }
  overview.append(liveRow);

  const stateGrid = el("div", {className: "operator-state-grid",
    id: "unified-advanced-status"});
  const ownershipLine = el("div", {className: "operator-state-line operator-ownership-line"});
  ownershipLine.append(
    el("span", {className: "operator-label"}, "Service & ownership details"),
    el("span", {id: "unified-ownership-detail"}, "—"));
  const restorationLine = el("div", {className: "operator-state-line operator-restoration-line"});
  restorationLine.append(
    el("span", {className: "operator-label"}, "Restoration"),
    el("strong", {className: "operator-state-value", id: "unified-restoration",
      dataset: {state: "unknown", tone: "neutral"}}, "—"),
    el("span", {id: "unified-restoration-detail"}, ""));
  stateGrid.append(ownershipLine, restorationLine);

  const warnings = el("div", {className: "operator-active-warnings",
    id: "operator-active-warnings", "aria-label": "Active warnings", hidden: "hidden"});
  overview.append(warnings);

  const feedback = el("p", {className: "unified-feedback",
    id: "unified-feedback", role: "status", "aria-live": "polite"});
  feedback.hidden = true;
  overview.append(feedback);

  overview.append(stateGrid);

  const editor = el("div", {className: "unified-profile-editor operator-profile-editor",
    id: "unified-profile-editor", hidden: "hidden"});
  const editorHead = el("div", {className: "unified-profile-head"});
  editorHead.append(
    el("strong", {}, "Automatic operating profile (Fixed Passive)"),
    el("span", {className: "unified-profile-active", id: "unified-profile-active-summary"}, "—"),
    el("span", {className: "unified-profile-draft", id: "unified-profile-draft-summary"}, ""));
  editor.append(editorHead);
  const profileGrid = el("div", {className: "unified-profile-grid"});
  const numberField = (key, label, unit) => {
    const wrap = el("label", {className: "unified-profile-field"});
    wrap.append(el("span", {}, `${label}${unit ? ` (${unit})` : ""}`));
    const input = el("input", {type: "number", step: "1", name: key,
      id: `unified-profile-${key === "gdes_w" ? "gdes" :
        key === "blo_w" ? "blo" : "bup"}`, autocomplete: "off"});
    input.addEventListener("input", () => {
      state.profileDraft = {...(state.profileDraft || {}), [key]: input.value};
      state.profileDraftDirty = true;
      state.message = "";
      renderProfileEditor();
      renderOverview();
    });
    wrap.append(input);
    profileGrid.append(wrap);
    return input;
  };
  const modeInput = el("input", {type: "text", name: "mode", id: "unified-profile-mode",
    value: "3", disabled: "disabled", autocomplete: "off"});
  const modeField = el("label", {className: "unified-profile-field"});
  modeField.append(el("span", {}, "Operating mode"), modeInput);
  profileGrid.append(modeField);
  const gdesInput = numberField("gdes_w", "Grid power target", "W");
  const bloInput = numberField("blo_w", "Battery minimum", "W");
  const bupInput = numberField("bup_w", "Maximum battery charging power", "W");
  const timeoutInput = el("input", {type: "text", name: "timeout_s",
    id: "unified-profile-timeout", value: "0", disabled: "disabled",
    autocomplete: "off"});
  const timeoutField = el("label", {className: "unified-profile-field"});
  timeoutField.append(el("span", {}, "Command timeout"), timeoutInput);
  profileGrid.append(timeoutField);
  const actionInput = el("input", {type: "text", name: "timeout_action",
    id: "unified-profile-action", value: "0", disabled: "disabled",
    autocomplete: "off"});
  const actionField = el("label", {className: "unified-profile-field"});
  actionField.append(el("span", {}, "Timeout action"), actionInput);
  profileGrid.append(actionField);
  editor.append(profileGrid);
  const profileActions = el("div", {className: "unified-profile-actions"});
  const review = el("button", {type: "button", className: "ems-primary operator-btn primary",
    id: "unified-profile-review", title: "Review exact profile change before applying"}, "Review & apply");
  const reset = el("button", {type: "button", className: "ems-secondary",
    id: "unified-profile-reset"}, "Reset draft");
  const availability = el("span", {className: "unified-profile-availability",
    id: "unified-profile-availability", role: "status"}, "");
  review.addEventListener("click", () => { reviewProfileApply().catch(console.error); });
  reset.addEventListener("click", resetProfileDraft);
  profileActions.append(review, reset, availability);
  editor.append(profileActions);

  const namedRow = el("div", {className: "unified-profiles-row"});
  const selectWrap = el("label", {className: "unified-profile-field"});
  selectWrap.append(el("span", {}, "Named operating profiles"));
  const profileSelect = el("select", {id: "unified-profile-select",
    "aria-label": "Named operating profile"});
  profileSelect.addEventListener("change", () => {
    state.profileSelectValue = profileSelect.value;
    updateProfileSelects();
  });
  selectWrap.append(profileSelect);
  namedRow.append(selectWrap);
  const nameWrap = el("label", {className: "unified-profile-field"});
  nameWrap.append(el("span", {}, "Profile name"));
  const profileName = el("input", {type: "text", id: "unified-profile-name",
    name: "unified_profile_name", maxlength: "48", autocomplete: "off",
    title: "1..48 characters: letters, digits, spaces, dot, underscore or hyphen"});
  nameWrap.append(profileName);
  namedRow.append(nameWrap);
  const labelWrap = el("label", {className: "unified-profile-field"});
  labelWrap.append(el("span", {}, "Label"));
  const profileLabel = el("input", {type: "text", id: "unified-profile-label",
    name: "unified_profile_label", maxlength: "80", autocomplete: "off"});
  labelWrap.append(profileLabel);
  namedRow.append(labelWrap);
  const load = el("button", {type: "button", className: "ems-secondary",
    id: "unified-profile-load"}, "Load into draft");
  const save = el("button", {type: "button", className: "ems-secondary",
    id: "unified-profile-save"}, "Save profile");
  const overwriteLabel = el("label", {className: "unified-profile-check"});
  const overwrite = el("input", {type: "checkbox", id: "unified-profile-overwrite"});
  overwriteLabel.append(overwrite, el("span", {}, "Overwrite"));
  const remove = el("button", {type: "button", className: "ems-secondary ems-danger",
    id: "unified-profile-delete"}, "Delete");
  const note = el("span", {className: "ems-hint", id: "unified-profile-note"},
    "Saving, loading or deleting a named profile never activates it or writes the inverter.");
  load.addEventListener("click", loadSelectedProfile);
  save.addEventListener("click", () => { saveNamedProfile().catch(console.error); });
  remove.addEventListener("click", () => { deleteSelectedProfile().catch(console.error); });
  for (const input of [profileName, profileLabel]) {
    input.addEventListener("input", () => renderProfileEditor());
  }
  namedRow.append(load, save, overwriteLabel, remove);
  editor.append(namedRow, note);
  overview.append(editor);

  state.elements.overview = overview;
  state.elements.deviceName = identity.querySelector("#unified-device-name");
  state.elements.deviceStatus = identity.querySelector("#unified-device-status");
  state.elements.controlModeCard = controlCard.card;
  state.elements.controlMode = controlCard.value;
  state.elements.controlModeDetail = controlCard.detail;
  state.elements.operatingModeCard = operatingCard.card;
  state.elements.mode = operatingCard.value;
  state.elements.modeDetail = operatingCard.detail;
  state.elements.emsRegulationCard = regulationCard.card;
  state.elements.emsRegulation = regulationCard.value;
  state.elements.emsRegulationDetail = regulationCard.detail;
  state.elements.ownership = controlCard.value;
  state.elements.operation = controlCard.detail;
  state.elements.ownershipDetail = ownershipLine.querySelector("#unified-ownership-detail");
  state.elements.applied = applied;
  state.elements.appliedDetail = appliedDetail;
  state.elements.storedTarget = storedTarget;
  state.elements.storedTargetDetail = storedTargetDetail;
  state.elements.pending = pending;
  state.elements.pendingDetail = pendingDetail;
  state.elements.restoration = restorationLine.querySelector("#unified-restoration");
  state.elements.restorationDetail = restorationLine.querySelector("#unified-restoration-detail");
  state.elements.operatorWarnings = warnings;
  state.elements.editToggle = editToggle;
  state.elements.feedback = feedback;
  state.elements.liveStamp = liveStamp;
  state.elements.profileEditor = editor;
  state.elements.profileActiveSummary = editorHead.querySelector(
    "#unified-profile-active-summary");
  state.elements.profileDraftSummary = editorHead.querySelector(
    "#unified-profile-draft-summary");
  state.elements.profile_mode = modeInput;
  state.elements.profile_timeout = timeoutInput;
  state.elements.profile_action = actionInput;
  state.elements.profile_gdes_w = gdesInput;
  state.elements.profile_blo_w = bloInput;
  state.elements.profile_bup_w = bupInput;
  state.elements.profileReview = review;
  state.elements.profileReset = reset;
  state.elements.profileAvailability = availability;
  state.elements.profileSelect = profileSelect;
  state.elements.profileName = profileName;
  state.elements.profileLabel = profileLabel;
  state.elements.profileLoad = load;
  state.elements.profileSave = save;
  state.elements.profileDelete = remove;
  state.elements.profileOverwrite = overwrite;
  state.elements.profileNote = note;
  state.elements.profileEditor = editor;
  return overview;
}

function buildProfileModal() {
  const modal = el("div", {
    className: "control-auth-modal control-modal-standard",
    id: "unified-profile-apply-modal", hidden: "hidden",
  });
  const card = el("section", {
    className: "control-card control-auth-dialog unified-dialog " +
      "control-modal-card control-modal-primary",
    id: "unified-profile-apply-card", role: "dialog", "aria-modal": "true",
    "aria-labelledby": "unified-profile-apply-title", tabindex: "-1",
  });
  const head = el("div", {
    className: "control-auth-dialog-head control-modal-head",
  });
  const heading = el("div", {className: "control-modal-heading"});
  heading.append(
    el("span", {className: "control-modal-eyebrow"}, "Profile change"),
    el("h3", {id: "unified-profile-apply-title"},
      "Review automatic profile change"));
  const close = el("button", {
    type: "button", className: "control-modal-close",
    id: "unified-profile-apply-close",
    "aria-label": "Close profile change review",
  }, "Close");
  head.append(heading, close);
  card.append(head);
  const body = el("div", {
    className: "unified-dialog-body control-modal-body",
    id: "unified-profile-apply-body", "aria-live": "polite",
  });
  const actions = el("div", {className: "control-modal-footer"});
  const cancel = el("button", {type: "button",
    id: "unified-profile-apply-cancel"}, "Cancel");
  const confirm = el("button", {type: "button", className: "control-primary",
    id: "unified-profile-apply-confirm"}, "Apply profile change");
  confirm.addEventListener("click", () => { confirmProfileApply().catch(console.error); });
  cancel.addEventListener("click", closeProfileModal);
  close.addEventListener("click", closeProfileModal);
  actions.append(cancel, confirm);
  card.append(body, actions);
  modal.append(card);
  modal.addEventListener("click", event => {
    if (event.target === modal) closeProfileModal();
  });
  bindControlModalKeyboard(modal, card, closeProfileModal);
  state.elements.profileModal = modal;
  state.elements.profileModalBody = body;
  state.elements.profileConfirm = confirm;
  state.elements.profileCancel = cancel;
  state.elements.profileModalClose = close;
  return modal;
}

function buildRestoreModal() {
  const modal = el("div", {
    className: "control-auth-modal control-modal-standard",
    id: "unified-stop-restore-modal", hidden: "hidden",
  });
  const card = el("section", {
    className: "control-card control-auth-dialog unified-dialog " +
      "control-modal-card control-modal-danger",
    id: "unified-stop-restore-card", role: "dialog", "aria-modal": "true",
    "aria-labelledby": "unified-stop-restore-title", tabindex: "-1",
  });
  const head = el("div", {
    className: "control-auth-dialog-head control-modal-head",
  });
  const heading = el("div", {className: "control-modal-heading"});
  heading.append(
    el("span", {className: "control-modal-eyebrow"}, "Stop & Restore"),
    el("h3", {id: "unified-stop-restore-title"},
      "Review Stop & Restore destination"));
  const close = el("button", {
    type: "button", className: "control-modal-close",
    id: "unified-stop-restore-close",
    "aria-label": "Close Stop and Restore review",
  }, "Close");
  head.append(heading, close);
  card.append(head);
  const body = el("div", {
    className: "unified-dialog-body control-modal-body",
    id: "unified-stop-restore-body", "aria-live": "polite",
  });
  const actions = el("div", {className: "control-modal-footer"});
  const cancel = el("button", {type: "button",
    id: "unified-stop-restore-cancel"}, "Cancel");
  const confirm = el("button", {type: "button", className: "control-restore-button",
    id: "unified-stop-restore-confirm"}, "Confirm Stop & Restore");
  confirm.addEventListener("click", () => { confirmRestoreAction().catch(console.error); });
  cancel.addEventListener("click", closeRestoreModal);
  close.addEventListener("click", closeRestoreModal);
  actions.append(cancel, confirm);
  card.append(body, actions);
  modal.append(card);
  modal.addEventListener("click", event => {
    if (event.target === modal) closeRestoreModal();
  });
  bindControlModalKeyboard(modal, card, closeRestoreModal);
  state.elements.restoreModal = modal;
  state.elements.restoreModalBody = body;
  state.elements.restoreConfirm = confirm;
  state.elements.restoreCancel = cancel;
  state.elements.restoreModalClose = close;
  return modal;
}

async function confirmRestoreAction() {
  if (state.restoreModal.busy) return;
  state.restoreModal.busy = true;
  state.restoreModal.error = "";
  renderRestoreModal();
  const ok = await runExecutionAction("stop-restore", "Stop & Restore", {
    skipConfirm: true,
  });
  state.restoreModal.busy = false;
  if (ok) {
    state.restoreModal.open = false;
  } else {
    state.restoreModal.error = state.error && state.error.includes("Stale")
      ? "Authoritative status is stale; wait for a fresh status before Stop & Restore."
      : (state.error || "Stop & Restore was refused.");
  }
  renderRestoreModal();
  renderOverview();
}

function setOperatorActionMessage(text, tone = "warning") {
  const node = state.elements?.operatorActionMessage;
  if (!node) return;
  node.textContent = text || "";
  node.hidden = !text;
  applyMessageSeverity(node, tone);
}

function controlModeInfo(controller, {configured = false, staleControls = false} = {}) {
  const manualContext = manualControlContext(controller);
  const ems = emsRegulationStatus(controller);
  const execution = controller?.execution || {};
  const auth = manualContext.auth || {};
  const stateName = ems.rawState || execution.state || "monitoring";
  const restorationObligation = Boolean(
    execution.restoration_required === true ||
    execution.feed_in_limit_restoration_required === true ||
    execution.power_factor_restoration_required === true ||
    execution.peak_shaving_restoration_required === true ||
    execution.operating_mode_restoration_required === true);
  const restorationFailed = execution.restoration_failed === true;
  const unresolved = Boolean(
    execution.unresolved_write || execution.recovery_required === true ||
    restorationFailed || execution.state_persistence_failed === true ||
    execution.execution_state_corrupt === true);
  const ownershipActive = Boolean(
    ems.holdingOwnership || execution.ownership?.held === true ||
    ems.activeRegulation);
  const manualOwnership = manualContext.manualOwnership;
  const manualSessionActive = manualContext.manualSessionActive;
  const authGranted = Boolean(auth.granted);
  const manualLease = Boolean(manualContext.manualLease);
  const manualActive = Boolean(
    manualOwnership || manualSessionActive || authGranted || manualLease);
  const transitional = ["starting", "activating", "recovering",
    "communication_lost", "restoring"].includes(stateName);
  const emsSelected = !manualActive && Boolean(controller) &&
    Boolean(ems.activeRegulation || ems.holdingOwnership || transitional ||
      stateName === "paused");
  let selected;
  if (manualActive) selected = "manual";
  else if (configured && !controller) selected = "blocked";
  else if (emsSelected) selected = "ems";
  else if (state.controlModeOverride === "manual" &&
      !unresolved && !restorationObligation) selected = "manual";
  else if (stateName === "monitoring" && !restorationObligation &&
      !unresolved && !ownershipActive) selected = "local";
  else selected = "blocked";
  const cleanLocal = selected === "local" && !staleControls;
  return {
    manualContext, ems, execution, auth, stateName, restorationObligation,
    restorationFailed, unresolved, ownershipActive, manualOwnership,
    manualSessionActive, authGranted, manualLease, manualActive,
    transitional, selected, cleanLocal,
  };
}

function primaryRestorationState(controller, modeInfo, {configured}) {
  const manualState = state.manual || {};
  const manualPayload = manualState.payload || null;
  const manualAction = manualState.restorationAction || null;
  const manualFallbackDestination = manualRestorationDestination(manualPayload);
  const manualCandidate = {
    kind: "manual",
    label: "Restore & finish",
    actionLabel: "Restore manual session & finish",
    destination: manualAction?.destination || manualFallbackDestination.text,
    destinationLabel: manualFallbackDestination.label,
    available: Boolean(manualAction?.available),
    reason: manualAction?.reason || (manualAction
      ? "Restoration is unavailable." : "Waiting for manual control state."),
    title: manualAction?.title || "",
    obligation: Boolean(manualAction?.obligated || modeInfo.manualSessionActive),
  };
  const stopAvailability = stopRestoreApplicability(controller, {
    manualSessionActive: modeInfo.manualSessionActive,
  });
  const emsDestination = emsRestorationDestination(controller);
  const preview = restorationPreview(controller);
  const fallbackEmsLabel = preview?.available && preview.destination
    ? formatDestinationProfile(preview.destination)
    : "Captured original destination unavailable";
  const emsCandidate = {
    kind: "ems",
    label: "Stop & Restore",
    actionLabel: "Stop EMS & restore captured original",
    destination: emsDestination?.text || fallbackEmsLabel,
    destinationLabel: "Captured original",
    available: Boolean(stopAvailability.available),
    reason: stopAvailability.reason || "",
    title: stopAvailability.available
      ? "Stop automatic EMS and restore the exact captured original destination after confirmation."
      : stopAvailability.reason || "Restoration is unavailable.",
    obligation: Boolean(modeInfo.restorationObligation ||
      modeInfo.restorationFailed ||
      (preview && preview.available)),
  };
  const candidates = [manualCandidate, emsCandidate];
  const available = candidates.filter(item => item.available);
  const ambiguous = available.length > 1 &&
    available[0].destination !== available[1].destination;
  const preferredKind = modeInfo.selected === "manual" ||
    modeInfo.manualOwnership ? "manual" : "ems";
  let selected = available.find(item => item.kind === preferredKind) || available[0];
  if (ambiguous) {
    const persisted = candidates.find(item => item.kind === state.restorationChoice &&
      item.available);
    selected = persisted || null;
  } else if (!selected) {
    selected = candidates.find(item => item.kind === preferredKind) || manualCandidate;
  }
  return {candidates, ambiguous, selected, manualCandidate, emsCandidate};
}

function manualRestorationModalOptions(controller, modeInfo, destinationText) {
  const manualState = state.manual || {};
  const payload = manualState.payload || {};
  const manual = payload.manual_research || {};
  const session = payload.session || {};
  const restoration = manual.restoration || {};
  const current = restoration.current_verified_values ||
    session.current_verified_values || {};
  const destination = restoration.original_values ||
    session.original_values || {};
  const table = profileComparisonTable(current, destination, {
    currentLabel: "Current verified",
    destinationLabel: "Restoration destination",
    title: "Current settings vs captured restoration destination",
  });
  const retainsPeak = Boolean(
    restoration.persistent_thresholds_retained ||
    restoration.peak_restoration_classification &&
    String(restoration.peak_restoration_classification).startsWith("B_"));
  const warnings = [
    "The active manual session restores its captured destination before Local control becomes clean.",
    retainsPeak
      ? "Accepted classification B restores the original operating mode only and retains configured persistent Peak Shaving thresholds."
      : "Restoration is verified by immediate readback and is never retried automatically.",
  ];
  const details = [
    `Manual session: ${session.session_id || manualState.session_id || "—"}`,
    `Restoration destination: ${destinationText}`,
    `Destination scope: ${restoration.destination ||
      payload.restoration_destination || "captured_original"}`,
    `Raw current fields: ${rawProfileFieldsText(current)}`,
    `Raw destination fields: ${rawProfileFieldsText(destination)}`,
    "No further experimental write is sent while restoring and switching to Local.",
  ];
  if (restoration.last_restore?.status) {
    details.push(`Last restoration status: ${restoration.last_restore.status}`);
  }
  return {
    title: "Restore original settings and switch to Local control?",
    actionLabel: "Restore & switch to Local",
    cancelLabel: "Stay in Manual",
    message: "Switching to Local requires the active manual session to restore " +
      "its captured destination first. Review the current and destination values " +
      "before confirming; nothing is sent until you confirm.",
    tone: "danger",
    eyebrow: "Local restoration",
    table,
    warnings,
    details,
    detailsSummary: "Technical details — session and restoration context",
  };
}

function emsActionModalOptions(controller, action, label, {
  supervised = false, payload = {},
} = {}) {
  const config = configValues();
  const current = appliedProfileForOverview(controller) || {};
  const desired = config.desired || controller?.configuration?.desired ||
    controller?.profile?.desired || {};
  let table = null;
  let title = `${label}?`;
  let actionLabel = label;
  let message = "Review the action and its settings impact before confirming.";
  let warnings = [];
  let details = [
    `Action: ${action}`,
    `Profile: fixed_passive`,
    `Payload: ${JSON.stringify(payload || {})}`,
  ];
  if (action === "start") {
    title = supervised ? "Start supervised EMS commissioning?"
      : "Start external EMS regulation?";
    actionLabel = supervised ? "Start supervised EMS" : "Start EMS regulation";
    message = "Start autonomous Fixed Passive EMS control? Exclusive ownership " +
      "is acquired and only differing settings are written after fresh preflight " +
      "and immediate readback verification.";
    const target = startTargetProfile(controller);
    table = profileComparisonTable(current, target, {
      currentLabel: "Current verified",
      destinationLabel: "EMS stored profile",
      title: "Current settings vs EMS stored profile",
    });
    warnings = [
      "Fresh preflight, ownership validation and immediate FC03 readback are required before any write.",
      "Restoration obligations, authorization scope and write reserve are preserved; no automatic retry.",
    ];
    if (pendingReferenceInfo(controller).pending &&
        !sameProfile(target, desired)) {
      warnings.push("Start resumes the last active applied profile; pending " +
        "stored-reference changes remain pending until explicit Activate reference.");
    }
    if (supervised) {
      warnings.push("Single bounded supervised attempt; manual supervision and Stop & Restore remain required.");
    } else {
      warnings.push("Exclusive autonomous ownership is acquired; only differing settings are written.");
    }
  } else if (action === "transfer-activate") {
    title = "Transfer manual settings and activate EMS?";
    actionLabel = "Transfer & activate EMS";
    message = "Transfer the verified current manual settings into autonomous EMS " +
      "regulation? This separate explicit action preserves existing restoration " +
      "obligations and requires fresh preflight and immediate readback.";
    const manualDestination = verifiedManualProfileForTransfer();
    const destination = manualDestination || desired;
    const active = activeProfile(controller) || current;
    table = profileComparisonTable(active, destination, {
      currentLabel: "Current EMS applied profile",
      destinationLabel: manualDestination
        ? "Manual settings to transfer" : "EMS stored profile",
      title: manualDestination
        ? "Current EMS profile vs verified manual settings to transfer"
        : "Current EMS profile vs EMS stored profile",
    });
    warnings = [
      "No intermediate restoration is performed; settings and ownership transfer explicitly.",
      "Fresh preflight, change-only writes and immediate FC03 readback are required.",
      "Restoration obligations and write reserve are preserved; no automatic retry.",
    ];
  } else if (action === "activate-reference") {
    title = "Activate the stored EMS reference?";
    actionLabel = "Activate stored reference";
    message = "Apply the stored EMS reference now? The controller runs fresh " +
      "preflight and change-only writes while preserving the restoration " +
      "obligation and reserve.";
    const active = activeProfile(controller) || config.actual || {};
    table = profileComparisonTable(active, desired, {
      currentLabel: "Active applied profile",
      destinationLabel: "Stored desired reference",
      title: "Active applied profile vs stored desired reference",
    });
    warnings = [
      "Only differing settings are written after fresh preflight and immediate readback.",
      "Restoration obligation and restoration write reserve remain preserved.",
    ];
  } else if (action === "reconcile") {
    title = "Reconcile unresolved physical write?";
    actionLabel = "Reconcile (read-only)";
    message = "Reconcile the unresolved write with a fresh read-only read? " +
      "No physical write is sent.";
    warnings = [
      "Read-only reconciliation; no physical command or restoration write is transmitted.",
    ];
  }
  return {
    confirmTitle: title,
    confirmActionLabel: actionLabel,
    confirmMessage: message,
    confirmTable: table,
    confirmWarnings: warnings,
    confirmDetails: details,
    confirmDetailsSummary: "Technical details — action and safety context",
  };
}

function renderPrimaryOperatorControls({controller, configured, staleControls}) {
  const primaryHost = state.elements.primaryHost || state.elements.body;
  if (!primaryHost) return;
  let primarySection = document.getElementById("operator-primary-actions");
  if (!primarySection || primarySection.parentElement !== primaryHost) {
    primarySection = el("section", {
      className: "operator-primary-actions", id: "operator-primary-actions",
      "aria-label": "Operator control choices",
    });
    primaryHost.append(primarySection);
  }
  primarySection.replaceChildren();
  const actionMessage = el("p", {
    className: "operator-action-message", id: "operator-action-message",
    role: "status", "aria-live": "polite",
  });
  actionMessage.hidden = true;
  state.elements.operatorActionMessage = actionMessage;
  const modeInfo = controlModeInfo(controller, {configured, staleControls});
  const {
    manualContext, ems, execution, stateName, restorationObligation,
    restorationFailed, unresolved, manualOwnership, manualSessionActive,
    authGranted, selected, cleanLocal,
  } = modeInfo;
  const controlBody = document.getElementById("control-body");
  if (controlBody) {
    controlBody.dataset.controlMode = selected;
    controlBody.dataset.controlModeClean = String(cleanLocal);
  }
  const manualState = state.manual || {};
  const manualAction = manualState.restorationAction || null;
  const manualRestoreDestination = manualAction?.destination ||
    manualRestorationDestination(manualState.payload).text;
  const stopAvailability = stopRestoreApplicability(controller, {
    manualSessionActive,
  });
  const startAvailability = actionAvailability(execution, "start");
  const manualControlAvailability = actionAvailability(execution, "manual-control");
  const releaseAvailability = execution.actions &&
      Object.prototype.hasOwnProperty.call(execution.actions,
        "release-manual-ownership")
    ? actionAvailability(execution, "release-manual-ownership")
    : {available: false, reason:
      "This controller does not support releasing idle manual ownership."};
  const busyReason = state.actionBusy ? "Action in progress." :
    (staleControls ? "Wait for fresh authoritative status before changing control mode." : "");

  const localTransition = (() => {
    if (selected === "local" && cleanLocal) {
      return {available: true, reason: "", action: "none"};
    }
    if (selected === "manual") {
      if (manualSessionActive) {
        const available = Boolean(manualAction?.available);
        return {
          available,
          action: available ? "manual_restore" : "blocked",
          reason: available ? "" : (manualAction?.reason ||
            "Restore and finish the active manual session before Local control."),
        };
      }
      if (busyReason) return {available: false, reason: busyReason, action: "blocked"};
      if (restorationFailed || execution.unresolved_write ||
          execution.recovery_required === true) {
        if (stopAvailability.available) {
          return {available: true, reason: "", action: "stop_restore"};
        }
        return {available: false, action: "blocked",
          reason: stopAvailability.reason ||
            "Reconcile or restore recovery obligations before Local control."};
      }
      if (restorationObligation) {
        return {
          available: Boolean(stopAvailability.available),
          action: stopAvailability.available ? "stop_restore" : "blocked",
          reason: stopAvailability.available ? "" : (stopAvailability.reason ||
            "Resolve restoration obligations before Local control."),
        };
      }
      if (manualOwnership || stateName === "manual_ownership") {
        return {
          available: Boolean(releaseAvailability.available),
          action: releaseAvailability.available ? "release_manual" : "blocked",
          reason: releaseAvailability.available ? "" : (releaseAvailability.reason ||
            "Release idle manual ownership before Local control."),
        };
      }
      if (state.controlModeOverride === "manual") {
        return {available: true, reason: "", action: "clear_override"};
      }
      return {available: false, action: "blocked",
        reason: "Resolve manual control state before Local control."};
    }
    if (selected === "ems") {
      if (busyReason) return {available: false, reason: busyReason, action: "blocked"};
      if (stopAvailability.available) {
        return {available: true, reason: "", action: "stop_restore"};
      }
      return {available: false, action: "blocked",
        reason: stopAvailability.reason ||
          "Stop EMS and restore its captured original before Local control."};
    }
    if (selected === "blocked") {
      if (stopAvailability.available) {
        return {available: true, reason: "", action: "stop_restore"};
      }
      return {available: false, action: "blocked",
        reason: stopAvailability.reason ||
          "Recovery or restoration resolution is required before Local control."};
    }
    return {available: false, action: "blocked", reason: "Local control unavailable."};
  })();

  const manualTransition = (() => {
    if (selected === "manual") {
      if (busyReason) return {available: false, reason: busyReason, action: "blocked"};
      return {available: true, reason: "", action: "open_auth"};
    }
    if (busyReason) return {available: false, reason: busyReason, action: "blocked"};
    if (configured && !controller) {
      return {available: false, action: "blocked",
        reason: "Controller status unavailable — fail-closed before Manual control."};
    }
    if (unresolved) {
      return {available: false, action: "blocked",
        reason: "Resolve recovery or restoration obligations before Manual control."};
    }
    if (!configured || execution.configured !== true) {
      return {available: true, reason: "", action: "open_manual_auth"};
    }
    if (manualControlAvailability.available) {
      return {available: true, reason: "", action: "manual_control"};
    }
    return {available: false, action: "blocked",
      reason: manualControlAvailability.reason || "Manual control unavailable."};
  })();

  const emsTransition = (() => {
    if (selected === "ems") return {available: true, reason: "", action: "none"};
    if (busyReason) return {available: false, reason: busyReason, action: "blocked"};
    if (unresolved) {
      return {available: false, action: "blocked",
        reason: "Resolve recovery or restoration obligations before starting EMS."};
    }
    if (!configured) {
      return {available: false, action: "blocked",
        reason: "EMS controller is not configured for this Viewer."};
    }
    if (selected === "manual") {
      if (manualSessionActive) {
        return {available: false, action: "blocked",
          reason: "Restore & finish the active manual session before returning to EMS."};
      }
      if (startAvailability.available) {
        return {available: true, reason: "", action: "start"};
      }
      return {available: false, action: "blocked",
        reason: startAvailability.reason || "EMS start unavailable."};
    }
    if (startAvailability.available) {
      return {available: true, reason: "", action: "start"};
    }
    return {available: false, action: "blocked",
      reason: startAvailability.reason || "EMS start unavailable."};
  })();

  const localDetail = selected === "local" && cleanLocal
    ? "Inverter/LCD control · monitoring only"
    : localTransition.action === "manual_restore" ? "Restore manual session first"
      : localTransition.action === "stop_restore" ? "Stop EMS & restore original"
        : localTransition.action === "release_manual" ? "Release idle manual ownership"
          : "Inverter/LCD control";
  const manualDetail = selected === "manual"
    ? (manualSessionActive ? "Session active · Viewer manual control"
      : authGranted ? "Authorization active · open to start session"
        : "Authorize manual control")
    : "Authorize manual control";
  const emsDetail = selected === "ems"
    ? (ems.activeRegulation && execution.regulation_confirmed === true
      ? "Autonomous EMS regulation active"
      : stateName === "paused" ? "Paused · restoration obligation preserved"
        : "Autonomous external regulation")
    : "Autonomous external regulation";

  const authorityGroup = el("div", {
    className: "operator-authority-choice", id: "operator-authority-choice",
  });
  authorityGroup.append(el("span", {className: "operator-choice-title"},
    "Control mode"));
  const authoritySegmented = el("div", {
    className: "control-authority-segmented", id: "control-authority-segmented",
    role: "radiogroup", "aria-label": "Control mode",
    dataset: {controlMode: selected, cleanLocal: String(cleanLocal)},
  });
  const optionButton = (kind, label, detail, transition) => {
    const isSelected = selected === kind;
    const button = el("button", {
      type: "button", className: "control-authority-option",
      id: kind === "local" ? "control-authority-local"
        : kind === "manual" ? "ems-manual-control-open"
          : selected === "manual" ? "control-ems-return"
            : "control-authority-ems",
      role: "radio", "aria-checked": String(isSelected),
      dataset: {authority: kind, selected: String(isSelected),
        available: String(transition.available)},
      title: transition.reason || detail,
      disabled: !transition.available ? "disabled" : undefined,
      "aria-disabled": String(!transition.available),
    });
    button.append(
      el("strong", {className: "control-authority-title"}, label),
      el("span", {className: "control-authority-detail"}, detail));
    return button;
  };
  const localButton = optionButton("local", "Local", localDetail, localTransition);
  const manualButton = optionButton("manual", "Manual", manualDetail, manualTransition);
  const emsButton = optionButton("ems", "EMS", emsDetail, emsTransition);
  localButton.addEventListener("click", async () => {
    if (!localTransition.available) return;
    const action = localTransition.action;
    if (action === "none") return;
    if (action === "clear_override") {
      state.controlModeOverride = null;
      render();
      return;
    }
    if (action === "manual_restore") {
      const confirmed = await requestControlConfirmation(
        manualRestorationModalOptions(controller, modeInfo,
          manualRestoreDestination));
      if (!confirmed) return;
      state.controlModeOverride = null;
      state.pendingControlTransition = "local";
      state.pendingControlDevice = state.deviceId;
      window.dispatchEvent(new CustomEvent("ari:control-request-manual-restore"));
      return;
    }
    state.controlModeOverride = null;
    if (action === "stop_restore") {
      openRestoreModal();
      return;
    }
    if (action === "release_manual") {
      state.controlModeOverride = null;
      runExecutionAction("release-manual-ownership", "Switch to Local control", {})
        .catch(console.error);
    }
  });
  manualButton.addEventListener("click", () => {
    if (!manualTransition.available) return;
    const action = manualTransition.action;
    if (action === "none") return;
    if (action === "open_auth" || action === "open_manual_auth") {
      state.controlModeOverride = action === "open_manual_auth" ? "manual" : null;
      openManualControlPanel();
      window.dispatchEvent(new CustomEvent("ari:control-open-authorization"));
      render();
      return;
    }
    if (action === "manual_control") {
      state.controlModeOverride = "manual";
      runExecutionAction("manual-control", "Switch to Manual control", {
        openManual: true,
      }).then(ok => {
        if (!ok && !manualControlContext(mergedController()).manualOwnership) {
          state.controlModeOverride = null;
          render();
        }
      }).catch(console.error);
    }
  });
  emsButton.addEventListener("click", () => {
    if (!emsTransition.available) return;
    const action = emsTransition.action;
    if (action === "none") return;
    state.controlModeOverride = null;
    if (action === "start") {
      const supervised = Boolean(execution.supervised_commissioning ||
        execution.execution_mode === "supervised_commissioning");
      const options = emsActionModalOptions(
        controller, "start", supervised
          ? "Start supervised external EMS" : "Start external EMS",
        {supervised});
      runExecutionAction("start", supervised
        ? "Start supervised external EMS" : "Start external EMS",
      options).catch(console.error);
    }
  });
  authoritySegmented.append(localButton, manualButton, emsButton);
  authorityGroup.append(authoritySegmented);

  let modeStatusText = "";
  if (busyReason) modeStatusText = busyReason;
  else if (selected === "blocked") {
    if (configured && !controller) {
      modeStatusText = "Controller status unavailable — control mode unknown; fail-closed.";
    } else if (restorationFailed || execution.unresolved_write ||
        execution.recovery_required === true ||
        execution.execution_state_corrupt === true ||
        execution.state_persistence_failed === true) {
      modeStatusText = "Blocked/recovery required — reconcile or restore before selecting a clean control mode.";
    } else if (restorationObligation) {
      modeStatusText = "Restoration obligation remains — Local is not clean until restoration is confirmed.";
    } else {
      modeStatusText = "Control mode blocked in the current controller state.";
    }
  } else if (selected === "ems" && codeTransitional(stateName)) {
    modeStatusText = `EMS transitional state: ${stateName.replaceAll("_", " ")} — not clean Local or active EMS.`;
  } else if (selected === "manual" && manualOwnership && !manualSessionActive &&
      !authGranted) {
    modeStatusText = "Idle manual ownership — release to Local or authorize a manual session.";
  }
  if (modeStatusText) {
    authorityGroup.append(el("p", {
      className: "operator-authority-note", id: "control-authority-note",
    }, modeStatusText));
  }

  if (state.pendingControlTransition === "local" &&
      state.pendingControlDevice === state.deviceId && !state.actionBusy &&
      !manualSessionActive) {
    state.pendingControlTransition = null;
    state.pendingControlDevice = null;
    state.controlModeOverride = null;
    window.setTimeout(() => {
      if (restorationFailed || restorationObligation) {
        if (stopRestoreApplicability(controller, {manualSessionActive: false}).available) {
          openRestoreModal();
        } else {
          setOperatorActionMessage(
            "Manual session restored; restoration/recovery resolution is still required before Local.",
            "warning");
          render();
        }
      } else if (manualOwnership || stateName === "manual_ownership") {
        if (releaseAvailability.available) {
          runExecutionAction("release-manual-ownership", "Switch to Local control", {})
            .catch(console.error);
        } else {
          setOperatorActionMessage(releaseAvailability.reason ||
            "Manual ownership could not be released to Local.", "warning");
          render();
        }
      } else {
        render();
      }
    }, 0);
  }

  const restoration = primaryRestorationState(controller, modeInfo, {configured});
  const restorationRelevant = Boolean(
    restoration.ambiguous || restoration.manualCandidate.obligation ||
    restoration.emsCandidate.obligation ||
    restoration.manualCandidate.available ||
    restoration.emsCandidate.available ||
    restorationObligation || restorationFailed);
  const restorationGroup = el("div", {
    className: "operator-restoration-choice", id: "operator-restoration-choice",
    hidden: restorationRelevant ? undefined : "hidden",
  });
  restorationGroup.append(el("span", {className: "operator-choice-title"},
    "Restoration"));
  const destinationLine = el("span", {
    className: "operator-restoration-destination",
    id: "control-restoration-destination", role: "status",
  });
  const restorationReason = el("span", {
    className: "operator-restoration-reason", id: "control-restoration-reason",
  });
  const restorationSelect = el("select", {
    id: "control-restoration-scope", "aria-label": "Restoration obligation to apply",
    hidden: restoration.ambiguous ? undefined : "hidden",
  });
  restorationSelect.append(el("option", {value: ""},
    "Select which restoration obligation to apply…"));
  for (const candidate of restoration.candidates) {
    if (!candidate.available) continue;
    restorationSelect.append(el("option", {value: candidate.kind},
      `${candidate.label} — ${candidate.destination}`));
  }
  restorationSelect.value = restoration.selected?.kind || "";
  restorationSelect.addEventListener("change", () => {
    state.restorationChoice = restorationSelect.value || null;
    render();
  });
  const chosen = restoration.selected;
  const restorationButton = el("button", {
    type: "button",
    className: "control-restore-button control-restoration-action operator-btn destructive",
    id: chosen?.kind === "manual" ? "control-restore-finish" : "ems-stop-restore",
    dataset: {restorationKind: chosen?.kind || ""},
    disabled: (!chosen || !chosen.available || state.actionBusy) ? "disabled" : undefined,
    "aria-disabled": String(!chosen || !chosen.available || Boolean(state.actionBusy)),
  });

  const destinationText = restoration.ambiguous && !chosen
    ? "Select which restoration obligation to apply — the obligations have different destinations."
    : chosen
      ? `Destination: ${chosen.destination}`
      : "Destination unavailable";
  destinationLine.textContent = destinationText;
  const reasonText = restoration.ambiguous && !chosen
    ? "Explicit selection is required while both restoration obligations are available."
    : (chosen?.available ? "" : (chosen?.reason || "Restoration is unavailable."));
  restorationReason.textContent = reasonText;
  restorationReason.hidden = !reasonText;
  if (chosen) {
    restorationButton.textContent = chosen.label;
    restorationButton.title = chosen.available
      ? `${chosen.actionLabel}. Destination: ${chosen.destination}. ${chosen.title || ""}`.trim()
      : reasonText;
    restorationButton.setAttribute("aria-label",
      `${chosen.label} — destination ${chosen.destination}`);
    restorationButton.dataset.destination = chosen.destination;
  } else {
    restorationButton.textContent = restoration.ambiguous
      ? "Restore selected obligation" : "Restoration unavailable";
    restorationButton.title = reasonText;
  }
  restorationButton.addEventListener("click", () => {
    if (!chosen || !chosen.available || state.actionBusy) return;
    if (chosen.kind === "manual") {
      window.dispatchEvent(new CustomEvent("ari:control-request-manual-restore"));
    } else {
      openRestoreModal();
    }
  });
  restorationGroup.append(restorationSelect, destinationLine, restorationButton,
    restorationReason);

  const unavailable = el("details", {
    className: "operator-unavailable", id: "operator-unavailable-actions",
  });
  unavailable.append(el("summary", {}, "Unavailable actions"));
  const unavailableBody = el("div", {className: "operator-unavailable-body"});
  unavailable.append(unavailableBody);
  bindExpandable(unavailable, "inverter-control:operator-unavailable-actions",
    {defaultOpen: false});
  const actionReasons = [];
  const addUnavailableReason = (label, availability) => {
    if (!availability || availability.available) return;
    const reason = String(availability.reason || "Not available in the current state.")
      .replace(/\s+/g, " ").trim();
    actionReasons.push(`${label}: ${reason}`);
  };
  if (selected !== "local" && !localTransition.available) {
    addUnavailableReason("Local mode", localTransition);
  }
  if (selected !== "manual" && !manualTransition.available) {
    addUnavailableReason("Manual mode", manualTransition);
  }
  if (selected !== "ems" && !emsTransition.available) {
    addUnavailableReason("EMS mode", emsTransition);
  }
  if (execution.actions && Object.prototype.hasOwnProperty.call(
      execution.actions, "release-manual-ownership") &&
      !releaseAvailability.available && selected === "manual") {
    addUnavailableReason("Release idle manual ownership", releaseAvailability);
  }
  if (execution.actions && Object.prototype.hasOwnProperty.call(execution.actions, "reconcile")) {
    addUnavailableReason("Reconcile", actionAvailability(execution, "reconcile"));
  }
  if (restorationRelevant && actionReasons.length === 0) {
    // Keep the concise context explanation in the mode status/restoration area.
  }
  if (actionReasons.length) {
    unavailableBody.append(el("ul", {className: "operator-unavailable-list"},
      ...actionReasons.map(reason => el("li", {}, reason))));
  }
  unavailable.hidden = actionReasons.length === 0;

  const actions = el("div", {
    className: "ems-actions operator-buttons", id: "ems-controller-actions",
  });
  actions.append(authorityGroup);
  if (restorationRelevant) actions.append(restorationGroup);
  primarySection.append(actionMessage, actions, unavailable);
  state.elements.primarySection = primarySection;
}

function guardedActionFeedbackMessage(action, result, label) {
  if (result?.no_change === true) return `${label} already matched — no write sent`;
  if (result?.changed === false && result?.physical_transmission === false)
    return `${label}: no write sent`;
  return `${label} complete — readback verified`;
}

function renderGuardedEmsActions(host, {execution, staleControls}) {
  const guardedActions = [
    "apply-feed-in-limit", "restore-feed-in-limit",
    "apply-power-factor", "restore-power-factor",
    "apply-peak-shaving-thresholds", "restore-peak-shaving-thresholds",
    "set-operating-mode", "restore-operating-mode",
  ];
  if (!execution?.actions ||
      !guardedActions.some(action =>
        Object.prototype.hasOwnProperty.call(execution.actions, action))) {
    return;
  }
  const drafts = state.guardedDrafts;
  const observedMode = actualModeForOverview(mergedController());
  const actualMode = [0, 3, 4].includes(Number(observedMode))
    ? Number(observedMode) : Number(drafts.mode ?? 3);
  if (drafts.feedMode === undefined) drafts.feedMode = 0;
  if (drafts.feedPower === undefined) drafts.feedPower = 0;
  if (drafts.powerFactor === undefined) drafts.powerFactor = 1.0;
  if (drafts.peak1 === undefined) drafts.peak1 = 100;
  if (drafts.peak2 === undefined) drafts.peak2 = 100;
  if (drafts.mode === undefined) drafts.mode = Number.isFinite(actualMode) ? actualMode : 3;

  const section = el("section", {
    className: "ems-guarded-actions", id: "ems-guarded-actions",
    "aria-label": "Guarded EMS inverter functions",
  });
  section.append(el("span", {className: "operator-choice-title"},
    "Guarded EMS functions"));
  section.append(el("p", {className: "ems-guarded-note", id: "ems-guarded-note"},
    "Existing controller-authorized commands only. Editable values are limited to " +
    "the displayed effective ranges; the controller authorization scope is enforced " +
    "again by the controller and gateway. Every command uses fresh preflight, " +
    "immediate readback, no automatic retry and its independent restoration obligation."));

  const busyReason = state.actionBusy ? "Action in progress." :
    (staleControls ? "Wait for fresh authoritative status." : "");
  const setDraft = (key, value) => { drafts[key] = value; };

  const row = (title, detail, controls, applyAction, applyLabel, applyPayload,
               applyOptions = {}, restoreOptions = {}) => {
    const {restoreAction, restoreLabel} = restoreOptions;
    const line = el("div", {className: "ems-guarded-row",
      dataset: {guarded: applyAction}});
    const head = el("div", {className: "ems-guarded-heading"});
    head.append(el("strong", {}, title), el("span", {className: "ems-guarded-detail"}, detail));
    const controlsHost = el("div", {className: "ems-guarded-controls"});
    controlsHost.append(...controls);
    const applyAvailability = actionAvailability(execution, applyAction);
    const applyEntry = execution?.actions?.[applyAction] || {};
    const applyWarnings = [
      ...(Array.isArray(applyEntry.warnings) ? applyEntry.warnings : []),
      ...(Array.isArray(applyOptions.warnings) ? applyOptions.warnings : []),
    ];
    const disabled = !applyAvailability.available || Boolean(busyReason);
    const applyButton = el("button", {
      type: "button", className: "operator-btn ems-primary", id: `ems-${applyAction}`,
      disabled: disabled ? "disabled" : undefined,
      "aria-disabled": String(disabled),
      title: busyReason || (applyAvailability.available
        ? `${applyLabel} with existing confirmation, preflight, readback and restoration`
        : applyAvailability.reason),
    }, applyLabel);
    applyButton.addEventListener("click", () => {
      if (disabled) return;
      let payload;
      try {
        payload = applyPayload();
      } catch (error) {
        state.error = sanitizeMessage(error, `${applyLabel} values are invalid`);
        state.feedback = {tone: "error", text: state.error};
        render();
        return;
      }
      const facts = [...(applyOptions.facts || [])];
      const modalWarnings = [...applyWarnings];
      runExecutionAction(applyAction, applyLabel, {
        confirmTitle: applyOptions.title || `${applyLabel}?`,
        confirmActionLabel: applyOptions.actionLabel || applyLabel,
        confirmMessage: applyOptions.message ||
          `Send one guarded ${applyLabel} command through the active EMS controller?`,
        confirmFacts: facts,
        confirmWarnings: modalWarnings,
        confirmDetails: applyOptions.details ||
          "Existing controller authorization, ownership, fresh preflight, exact readback, no automatic retry and independent restoration obligations remain enforced.",
        confirmDetailsSummary: "Technical details — action and safety context",
        payload,
      }).catch(console.error);
    });
    controlsHost.append(applyButton);
    if (restoreAction) {
      const restoreAvailability = actionAvailability(execution, restoreAction);
      const restoreDisabled = !restoreAvailability.available || Boolean(busyReason);
      const restoreButton = el("button", {
        type: "button", className: "operator-btn ems-secondary",
        id: `ems-${restoreAction}`,
        disabled: restoreDisabled ? "disabled" : undefined,
        "aria-disabled": String(restoreDisabled),
        title: busyReason || (restoreAvailability.available
          ? `Restore ${restoreLabel} to its captured original with exact readback`
          : restoreAvailability.reason),
      }, `Restore ${restoreLabel}`);
      restoreButton.addEventListener("click", () => {
        if (restoreDisabled) return;
        runExecutionAction(restoreAction, `Restore ${restoreLabel}`, {
          confirmTitle: `Restore ${restoreLabel}?`,
          confirmActionLabel: `Restore ${restoreLabel}`,
          confirmMessage: `Restore the captured original ${restoreLabel} through the EMS controller?`,
          confirmWarnings: [
            "Restoration writes the exact captured original words, requires fresh preflight and immediate readback, never retries automatically and preserves any other restoration obligations.",
          ],
          confirmDetails: "Existing controller restoration-budget, ownership, authorization and no-retry safeguards remain in force.",
        }).catch(console.error);
      });
      controlsHost.append(restoreButton);
    }
    const availabilityNote = el("span", {
      className: "ems-guarded-availability",
      title: applyAvailability.available ? "" : applyAvailability.reason,
    }, applyAvailability.available
      ? (applyWarnings.length ? "Available · see warning in confirmation" : "Available")
      : applyAvailability.reason);
    line.append(head, controlsHost, availabilityNote);
    section.append(line);
  };

  const numberInput = (id, value, {min, max, step, label}) => {
    const input = el("input", {
      type: "number", id, value: String(value), min: String(min),
      max: String(max), step: String(step), "aria-label": label,
    });
    return input;
  };

  const feedMode = el("select", {id: "ems-feed-in-mode", "aria-label": "Feed-in limitation mode"});
  feedMode.append(
    el("option", {value: "0"}, "0 · Disabled"),
    el("option", {value: "1"}, "1 · Default feed-in / anti-backflow"));
  feedMode.value = String(drafts.feedMode);
  feedMode.addEventListener("change", () => setDraft("feedMode", Number(feedMode.value)));
  const feedPower = numberInput("ems-feed-in-power", drafts.feedPower,
    {min: 0, max: 500, step: 100, label: "Feed-in power limit W"});
  feedPower.addEventListener("input", () => setDraft("feedPower", Number(feedPower.value)));
  row("Feed-in limitation (0x1023/2)", "Effective limit 0..500 W in 100 W steps (existing research/authorization cap preserved). ARI Passive is experimental: readback/restore verified, electrical effectiveness unverified.", [
    feedMode, feedPower, el("span", {className: "ems-guarded-unit"}, "W"),
  ], "apply-feed-in-limit", "Apply feed-in limit", () => {
    const mode = Number(feedMode.value);
    const power = finiteInteger(Number(feedPower.value));
    if (![0, 1].includes(mode)) throw new Error("Feed-in mode must be 0 or 1");
    if (power === null || power < 0 || power > 500 || power % 100 !== 0)
      throw new Error("Feed-in power must be 0..500 W in 100 W steps");
    return {mode, power_w: power};
  }, {
    title: "Apply feed-in limitation through EMS?",
    facts: [["Register", "0x1023/2 · two-word FC16"], ["Effective bound", "0..500 W in 100 W steps"]],
    warnings: [
      "Feed-in limitation readback is not proof of electrical curtailment; ARI Passive operation is an explicitly qualified experimental capability with electrical effectiveness unverified.",
    ],
  }, {
    restoreAction: "restore-feed-in-limit", restoreLabel: "feed-in limitation",
  });

  const pfInput = numberInput("ems-power-factor", drafts.powerFactor,
    {min: -1, max: 1, step: 0.01, label: "Power factor p.u."});
  pfInput.addEventListener("input", () => setDraft("powerFactor", Number(pfInput.value)));
  row("Power factor (0x1105/5 PF mode)", "PF magnitude 0.80..1.00 p.u.; negative sign selects the controller's signed PF encoding. ARI Passive PF verified 2026-12-30; other unverified device/mode combinations remain blocked by the controller.", [
    pfInput, el("span", {className: "ems-guarded-unit"}, "p.u."),
  ], "apply-power-factor", "Apply power factor", () => {
    const value = Number(pfInput.value);
    if (!Number.isFinite(value) || Math.abs(value) < 0.80 - 1e-9 ||
        Math.abs(value) > 1.0 + 1e-9)
      throw new Error("Power factor magnitude must be within 0.80..1.00 p.u.");
    return {power_factor: value};
  }, {
    title: "Apply power factor through EMS?",
    facts: [["Register", "0x1105/5 · PF mode flags + preserved block"]],
    warnings: [
      "The command preserves other 0x1105/5 block fields and restores the exact captured original block; mode applicability is enforced per exact device/firmware.",
    ],
  }, {
    restoreAction: "restore-power-factor", restoreLabel: "power factor block",
  });

  const peak1 = numberInput("ems-peak-threshold-1", drafts.peak1,
    {min: 100, max: 65535, step: 1, label: "Peak Shaving import threshold W"});
  peak1.addEventListener("input", () => setDraft("peak1", Number(peak1.value)));
  const peak2 = numberInput("ems-peak-threshold-2", drafts.peak2,
    {min: 100, max: 65535, step: 1, label: "Peak Shaving export threshold W"});
  peak2.addEventListener("input", () => setDraft("peak2", Number(peak2.value)));
  row("Peak Shaving thresholds (0x1130/4)", "Manufacturer-safe 100..65535 W per threshold; persistent NVM. Manual ordering requires verified Self-use mode 0 before mode 4; apply is unavailable in Passive/Peak mode.", [
    peak1, el("span", {className: "ems-guarded-unit"}, "W import"),
    peak2, el("span", {className: "ems-guarded-unit"}, "W export"),
  ], "apply-peak-shaving-thresholds", "Apply Peak Shaving thresholds", () => {
    const t1 = finiteInteger(Number(peak1.value));
    const t2 = finiteInteger(Number(peak2.value));
    if (t1 === null || t2 === null || t1 < 100 || t1 > 65535 ||
        t2 < 100 || t2 > 65535)
      throw new Error("Peak Shaving thresholds must be integers 100..65535 W");
    return {threshold_1_w: t1, threshold_2_w: t2};
  }, {
    title: "Apply persistent Peak Shaving thresholds through EMS?",
    facts: [["Register", "0x1130/4 · atomic four-word FC16"],
      ["Bounds", "100..65535 W per threshold"]],
    warnings: [
      "Thresholds persist in NVM and are not cleared by mode 0. Accepted classification B restores the original operating mode only and retains configured thresholds; apply is refused outside verified Self-use mode 0.",
    ],
  }, {
    restoreAction: "restore-peak-shaving-thresholds",
    restoreLabel: "Peak Shaving thresholds",
  });

  const modeSelect = el("select", {id: "ems-operating-mode", "aria-label": "Operating mode"});
  modeSelect.append(
    el("option", {value: "0"}, "0 · Self-use"),
    el("option", {value: "3"}, "3 · Passive"),
    el("option", {value: "4"}, "4 · Peak Shaving (thresholds must already be configured in Self-use)"));
  modeSelect.value = String([0, 3, 4].includes(Number(drafts.mode)) ? Number(drafts.mode) : 3);
  modeSelect.addEventListener("change", () => setDraft("mode", Number(modeSelect.value)));
  row("Operating mode (0x1110/1)", "Reviewed modes 0/3/4 only for reviewed exact identities; mode 4 additionally requires configured 100..65535 W thresholds in Self-use. Passive schedule and captured original restoration remain preserved.", [
    modeSelect,
  ], "set-operating-mode", "Apply operating mode", () => {
    const mode = Number(modeSelect.value);
    if (![0, 3, 4].includes(mode)) throw new Error("Mode must be 0, 3 or 4");
    return {mode};
  }, {
    title: "Apply operating mode through EMS?",
    facts: [["Register", "0x1110/1 · single-word FC16"],
      ["Observed mode", modeOperatorLabel(actualMode)]],
    warnings: [
      "Changing operating mode can change electrical behaviour; ARI 2026-12-30 Passive↔Peak-4 selection/restore was readback verified with thresholds and schedule unchanged but Peak Shaving electrical response is untested. The original mode is captured for explicit restoration.",
      "Mode 4 must not be treated as proven curtailment; configured thresholds are persistent NVM and are not modified by this action.",
    ],
  }, {
    restoreAction: "restore-operating-mode", restoreLabel: "operating mode",
  });

  host.append(section);
}

function codeTransitional(stateName) {
  return ["starting", "activating", "recovering",
    "communication_lost", "restoring"].includes(stateName);
}

function renderPanel() {
  const outerHost = state.elements.body;
  if (!outerHost) return;
  const configured = Boolean(state.status?.configured ??
    state.controlEnvelope?.configured ?? false);
  if (state.elements.emsSection)
    state.elements.emsSection.hidden = !configured;
  outerHost.replaceChildren();
  let detailsHost = state.elements.detailsHost;
  if (!detailsHost) {
    const details = el("details", {
      className: "operator-details-card", id: "control-details-diagnostics",
    });
    details.append(el("summary", {}, "Details / Diagnostics"));
    detailsHost = el("div", {className: "operator-details-body", id: "operator-details-body"});
    details.append(detailsHost);
    bindExpandable(details, "inverter-control:control-details-diagnostics",
      {defaultOpen: false});
    outerHost.append(details);
  }
  detailsHost.replaceChildren();
  const host = detailsHost;
  const setActionMessage = setOperatorActionMessage;
  const status = state.status || {};
  const controller = mergedController() || null;
  const online = state.online === true && controller;
  const linkTimeout = Boolean(
    !online && controller && (status.transient_timeout || status.persistent_timeout));
  const publication = publicationFor(controller);
  const publicationStale = Boolean(online && controller && !publicationIsFresh(controller));
  const staleControls = Boolean(linkTimeout || publicationStale || state.reconciling);
  renderPrimaryOperatorControls({
    controller: online || linkTimeout ? controller : null,
    configured,
    staleControls,
  });
  if (state.online === false && status.configured === false) {
    setActionMessage("Automatic EMS is not configured for this Viewer; manual control remains available.", "warning");
    host.append(el("div", {className: "ems-banner warning"},
      "EMS Controller proxy is not configured for this Viewer."));
    return;
  }
  if (!online && !linkTimeout) {
    setActionMessage(`Controller offline — ${status.error?.message || status.error || "unreachable"}`, "danger");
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

  // Advanced controller actions remain available in the collapsed details
  // area; the primary interface exposes only Control authority, operating
  // mode and the single context-sensitive restoration action.
  const ownership = overviewOwnership(controller);
  const manualContext = manualControlContext(controller);
  const manualMode = manualContext.manualOwnership;
  const manualSessionActive = manualContext.manualSessionActive;
  const actionButton = (action, label, id, {primary = false, danger = false,
    title = "", confirmText = "", confirmTitle = "", confirmActionLabel = "",
    confirmMessage = "", confirmTable = null, confirmWarnings = [],
    confirmDetails = "", openManual = false, payload = {},
    emergency = false, onClick = null, availabilityOverride = null} = {}) => {
    const availability = availabilityOverride ||
      actionAvailability(execution, action);
    const staleBlocked = staleControls && !emergency;
    const busyBlocked = Boolean(state.actionBusy);
    const availableForClick = availability.available && !staleBlocked &&
      !busyBlocked;
    let resolvedTitle = availability.available ? (title || label) : availability.reason;
    if (staleBlocked) {
      resolvedTitle = `Disabled while authoritative status is stale/timeout; wait for fresh status before using ${label}`;
    } else if (busyBlocked && availability.available) {
      resolvedTitle = "Action in progress.";
    } else if (emergency && staleControls && availability.available) {
      resolvedTitle = `${title || label} · emergency path: live controller revalidates authorization and restoration snapshot; displayed status is stale`;
    }
    const button = el("button", {
      type: "button",
      className: `operator-btn ${primary ? "ems-primary primary" : danger
        ? "ems-secondary destructive" : "ems-secondary secondary"}${danger ? " ems-danger" : ""}`,
      id,
      title: resolvedTitle,
      disabled: !availableForClick ? "disabled" : undefined,
      "aria-disabled": String(!availableForClick),
    }, busyBlocked ? `${label}…` : label);
    button.addEventListener("click", () => {
      if (!availableForClick) return;
      if (onClick) {
        onClick();
        return;
      }
      runExecutionAction(action, label, {
        confirmText, confirmTitle, confirmActionLabel, confirmMessage,
        confirmTable, confirmWarnings, confirmDetails, openManual, payload,
      }).catch(console.error);
    });
    return button;
  };
  const advancedActions = el("div", {
    className: "operator-advanced-actions", id: "ems-advanced-actions",
  });
  const startModal = emsActionModalOptions(
    controller, "start",
    supervised ? "Start supervised external EMS" : "Start external EMS",
    {supervised});
  const startButton = actionButton("start",
    supervised ? "Start supervised external EMS" : "Start external EMS",
    "ems-start-ems", {
      primary: true,
      title: supervised
        ? "Start one bounded supervised Fixed Passive commissioning attempt with fresh preflight, readback verification and continuous battery/protection monitoring"
        : (execution.active_profile
          ? "Return to the last active Fixed Passive profile with fresh preflight; pending stored reference changes require Activate reference"
          : "Load stored Fixed Passive profile, capture original obligation and start"),
      ...startModal,
    });
  const transferAvailability = manualSessionActive
    ? {available: false, reason: "Restore & finish the active manual session " +
        "before transferring settings to EMS."}
    : actionAvailability(execution, "transfer-activate");
  const transferModal = emsActionModalOptions(
    controller, "transfer-activate", "Transfer & Activate");
  const transferActivate = actionButton("transfer-activate", "Transfer & Activate",
    "ems-transfer-activate", {
      title: "Transfer verified manual settings/ownership without intermediate restoration",
      availabilityOverride: transferAvailability,
      ...transferModal,
    });
  const pauseButton = actionButton("pause", "Pause external EMS", "ems-pause-ems", {
    title: "Suspend automatic external regulation without changing inverter settings",
  });
  const reconcileModal = emsActionModalOptions(
    controller, "reconcile", "Reconcile", {payload: {confirm: true}});
  const reconcileButton = actionButton("reconcile", "Reconcile", "ems-reconcile", {
    title: "Read-only reconciliation of an unresolved physical write",
    ...reconcileModal,
    payload: {confirm: true},
  });
  advancedActions.append(el("span", {className: "operator-choice-title"},
    "Controller actions"), startButton, pauseButton, transferActivate, reconcileButton);
  host.append(advancedActions);
  renderGuardedEmsActions(host, {execution, staleControls});
  let actionRequired = "";
  let actionTone = "warning";
  if (linkTimeout || publicationStale || staleControls) {
    actionRequired = state.status?.persistent_timeout
      ? "Controller unreachable — wait for fresh status; restoration remains available with live validation."
      : "Authoritative status stale — wait for fresh status before mutating control; restoration remains live-validated.";
    actionTone = state.status?.persistent_timeout ? "danger" : "warning";
  } else if (manualMode && manualSessionActive) {
    actionRequired = "Manual session active — use the restoration action before returning to Automatic EMS.";
    actionTone = "warning";
  } else if (state.error) {
    actionRequired = state.error;
    actionTone = "danger";
  }
  setActionMessage(actionRequired, actionTone);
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

  // Compact stored vs actual settings (hidden unless editing or pending changes exist).
  const settings = el("section", {className: "ems-section ems-settings"});
  state.elements.emsSettings = settings;
  const pendingReferenceForSettings = pendingReferenceInfo(controller);
  const editVisible = Boolean(state.profileEditorOpen || state.profileDraftDirty ||
    pendingReferenceForSettings.pending || !hasActiveProfileContract(controller));
  settings.hidden = !editVisible;
  settings.append(el("div", {className: "ems-section-title"}, "Stored vs actual"));
  const header = el("div", {className: "ems-value-row ems-value-head"});
  header.append(el("span", {}, "Setting"), el("strong", {}, "Stored"),
    el("strong", {}, "Actual"), el("span", {}, "Status"));
  settings.append(header);
  settings.append(valueRow("Operating mode", modeOperatorLabel(desired.mode),
    modeOperatorLabel(actual.mode), "", differences.has("mode"), "mode"));
  settings.append(valueRow("Grid power target", desired.gdes_w, actual.gdes_w, "W",
    differences.has("gdes_w"), "gdes_w"));
  settings.append(valueRow("Battery minimum", desired.blo_w, actual.blo_w, "W",
    differences.has("blo_w"), "blo_w"));
  settings.append(valueRow("Maximum battery charging power",
    desired.bup_w, actual.bup_w, "W",
    differences.has("bup_w"), "bup_w"));
  settings.append(valueRow("Command timeout",
    timeoutFieldText(desired.timeout_s), timeoutFieldText(actual.timeout_s), "",
    differences.has("timeout_s"), "timeout_s"));
  settings.append(valueRow("Timeout action",
    desired.timeout_action ?? "—", actual.timeout_action ?? "—", "",
    differences.has("timeout_action"), "timeout_action"));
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
        const payload = {expected_desired: {...target}};
        const options = emsActionModalOptions(
          controller, "activate-reference", "Activate reference",
          {payload});
        runExecutionAction("activate-reference", "Activate reference", {
          ...options, payload,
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
  const storedEditor = collapsible(host, "editor", "Stored reference editor", body => {
    renderEditor(body, {staleControls, legacyController});
  });
  storedEditor.hidden = !editVisible;

  renderEvents(host);
}

function panelStatusSignature() {
  const status = state.status || {};
  const controller = mergedController() || {};
  const execution = controller.execution || {};
  const publication = publicationFor(controller) || {};
  const unified = state.unified || state.controlEnvelope?.control || null;
  const manualPayload = state.manual?.payload || null;
  return JSON.stringify({
    manualSession: Boolean(manualPayload?.session),
    manualSessionId: manualPayload?.session?.session_id || null,
    manualGuard: manualPayload?.manual_research?.ems_guard || null,
    manualOperator: manualPayload?.manual_research?.operator_status?.state || null,
    manualPending: state.manual?.pendingSummary || null,
    restorationAction: state.manual?.restorationAction || null,
    online: state.online,
    error: state.error,
    transient: status.transient_timeout,
    persistent: status.persistent_timeout,
    configured: status.configured ?? state.controlEnvelope?.configured,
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
    contract: Boolean(unified?.contract),
    activeProfile: execution.active_profile,
    desired: execution.desired,
    pending: execution.pending_reference_change,
    pendingFields: execution.pending_reference_change_fields,
    restoration: controller.restoration_preview || execution.restoration_preview,
    profiles: (state.profiles || []).map(item =>
      [item.name, item.label, item.digest]),
    writeManagement: execution.write_management,
    writeCount: execution.write_count_boot,
    restorationRequired: execution.restoration_required,
    feedback: state.feedback.text,
  });
}

async function refreshStatus({signal = undefined, force = false} = {}) {
  if (!state.open) return false;
  if (state.statusInFlight && !force) return false;
  if (force && state.statusController) state.statusController.abort();
  const seq = ++state.statusSeq;
  const controller = signal ? null : new AbortController();
  const activeSignal = signal || controller.signal;
  if (controller) state.statusController = controller;
  state.statusInFlight = true;
  let succeeded = false;
  try {
    const wantProfiles = Boolean(state.open && state.needsProfiles);
    const requestDeviceId = state.deviceId;
    const controlPromise = emsControllerControl(
      activeSignal, requestDeviceId).catch(error => {
      if (error?.name === "AbortError") throw error;
      return null;
    });
    const profilesPromise = wantProfiles
      ? emsControllerProfiles(activeSignal, requestDeviceId).catch(error => {
        if (error?.name === "AbortError") throw error;
        return null;
      })
      : Promise.resolve(null);
    const [result, controlResult, profilesResult] = await Promise.all([
      emsControllerStatus(activeSignal, 50, requestDeviceId),
      controlPromise,
      profilesPromise,
    ]);
    if (seq !== state.statusSeq || activeSignal.aborted ||
        requestDeviceId !== state.deviceId) return false;
    state.status = result;
    state.online = Boolean(result.online);
    state.events = result.events || [];
    state.controlEnvelope = controlResult || null;
    state.unified = controlResult?.control || null;
    if (wantProfiles) state.needsProfiles = false;
    if (profilesResult && profilesResult.online &&
        Array.isArray(profilesResult.profiles)) {
      state.profiles = profilesResult.profiles;
      state.profilesLoaded = true;
    } else if (state.unified && Array.isArray(state.unified.profiles)) {
      state.profiles = state.unified.profiles;
      state.profilesLoaded = true;
    }
    const linkTimeout = Boolean(result.transient_timeout || result.persistent_timeout);
    const controllerPayload = result.controller || {};
    const configSignature = JSON.stringify(controllerPayload.configuration || {});
    const needConfiguration = Boolean(
      result.online && !state.dirty && !state.profileDraftDirty && state.open &&
      (state.needsConfiguration || !state.configuration ||
       configSignature !== state.configurationSignature));
    if (needConfiguration) {
      try {
        const config = await emsControllerConfiguration(
          activeSignal, undefined, requestDeviceId);
        if (seq !== state.statusSeq || activeSignal.aborted ||
            requestDeviceId !== state.deviceId) return false;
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
    state.controlEnvelope = null;
    state.unified = null;
    state.error = `Viewer proxy error: ${error.message}`;
  } finally {
    if (state.statusController === controller) state.statusController = null;
    if (seq === state.statusSeq) state.statusInFlight = false;
  }
  state.loaded = true;
  renderSummary();
  renderOverview();
  renderProfileEditor();
  if (state.open) {
    const signature = panelStatusSignature();
    if (!state.dirty || signature !== state.panelStatusSignature) {
      const active = document.activeElement;
      const activeName = active?.getAttribute?.("name") || null;
      const activeId = active?.id || null;
      const selectionStart = typeof active?.selectionStart === "number"
        ? active.selectionStart : null;
      const selectionEnd = typeof active?.selectionEnd === "number"
        ? active.selectionEnd : null;
      state.panelStatusSignature = signature;
      renderPanel();
      if (activeName || activeId) {
        const replacement = state.elements.body?.querySelector(
          activeName ? `input[name="${activeName}"]`
            : `[id="${activeId}"]`);
        if (replacement) {
          replacement.focus();
          if (selectionStart !== null &&
              typeof replacement.setSelectionRange === "function") {
            try { replacement.setSelectionRange(selectionStart, selectionEnd); }
            catch (_error) { /* input type may not support selection */ }
          }
        }
      }
    }
  }
  if (state.profileModal.open) renderProfileModal();
  if (state.restoreModal.open) renderRestoreModal();
  return succeeded;
}

function render() {
  renderSummary();
  renderOverview();
  renderProfileEditor();
  if (state.open) renderPanel();
  if (state.profileModal.open) renderProfileModal();
  if (state.restoreModal.open) renderRestoreModal();
}

function emsSectionFallback() {
  const section = el("section", {className: "ems-controller-panel unified-ems-section",
    id: "ems-controller-panel", "aria-label": "Automatic control (EMS)"});
  const head = el("div", {className: "ems-section-head"});
  head.append(el("strong", {id: "ems-controller-title"}, "Automatic control"),
    el("span", {className: "control-panel-subtitle",
      id: "ems-controller-subtitle"}, "Loading controller state…"));
  const body = el("div", {className: "ems-controller-body",
    id: "ems-controller-body", "aria-live": "polite"});
  section.append(head, body);
  return section;
}

export function mountUnifiedControl({detailsHost = null, primaryHost = null} = {}) {
  const overview = buildOverview();
  const template = document.getElementById("unified-control-template");
  let emsSection;
  if (template?.content?.firstElementChild) {
    emsSection = template.content.firstElementChild.cloneNode(true);
  } else {
    emsSection = emsSectionFallback();
  }
  emsSection.classList.add("unified-ems-section", "operator-actions-section");
  state.elements.overview = overview;
  state.elements.emsSection = emsSection;
  state.elements.detailsHost = detailsHost;
  state.elements.primaryHost = primaryHost;
  state.elements.body = emsSection.querySelector("#ems-controller-body");
  state.elements.emsTitle = emsSection.querySelector("#ems-controller-title");
  state.elements.emsSubtitle = emsSection.querySelector("#ems-controller-subtitle");
  const profileModal = buildProfileModal();
  const restoreModal = buildRestoreModal();
  renderSummary();
  renderOverview();
  renderProfileEditor();
  renderPanel();
  return {overview, emsSection, profileModal, restoreModal};
}

export function setUnifiedControlDevice(deviceId) {
  const next = deviceId ? String(deviceId) : null;
  if (state.deviceId === next) return;
  state.deviceId = next;
  state.statusSeq++;
  if (state.statusController) {
    state.statusController.abort();
    state.statusController = null;
  }
  state.statusInFlight = false;
  state.status = null;
  state.controlEnvelope = null;
  state.unified = null;
  state.events = [];
  state.profiles = [];
  state.profilesLoaded = false;
  state.needsProfiles = true;
  state.configuration = null;
  state.configurationSignature = null;
  state.needsConfiguration = true;
  state.manual = null;
  state.drafts = {};
  state.dirty = false;
  state.editing = false;
  state.profileDraft = null;
  state.profileDraftDirty = false;
  state.loadedProfileName = null;
  state.profilePreview = null;
  state.profileModal = {open: false, busy: false, preview: null, error: ""};
  state.restoreModal = {open: false, busy: false, error: ""};
  state.profileEditorOpen = false;
  state.restorationChoice = null;
  state.pendingControlTransition = null;
  state.pendingControlDevice = null;
  state.controlModeOverride = null;
  state.panelStatusSignature = null;
  state.reconciling = false;
  state.loaded = false;
  state.online = null;
  state.error = "";
  state.message = "";
  state.feedback = {tone: "", text: ""};
  if (state.elements.profileModal) state.elements.profileModal.hidden = true;
  if (state.elements.restoreModal) state.elements.restoreModal.hidden = true;
}

export function setUnifiedControlActive(active) {
  state.open = Boolean(active);
  if (state.open) {
    state.needsProfiles = true;
    state.needsConfiguration = true;
    renderOverview();
    renderProfileEditor();
    return;
  }
  if (state.statusController) {
    state.statusController.abort();
    state.statusController = null;
  }
  state.statusInFlight = false;
  state.statusSeq++;
  state.reconciling = false;
  state.profileModal = {open: false, busy: false, preview: null, error: ""};
  state.restoreModal = {open: false, busy: false, error: ""};
  state.profileEditorOpen = false;
  if (state.elements.profileModal) state.elements.profileModal.hidden = true;
  if (state.elements.restoreModal) state.elements.restoreModal.hidden = true;
}

export function pauseUnifiedControl() {
  setUnifiedControlActive(false);
}

export function setUnifiedRefreshTrigger(trigger) {
  refreshHook = typeof trigger === "function" ? trigger : null;
}

export async function refreshUnifiedControl(options = {}) {
  return refreshStatus(options);
}

export function updateUnifiedManualState(data) {
  if (!state.elements.overview) return;
  if (data?.deviceId) setExpandableDevice(data.deviceId);
  state.manual = data || null;
  renderOverview();
  if (state.open) {
    const signature = panelStatusSignature();
    if (signature !== state.panelStatusSignature) {
      state.panelStatusSignature = signature;
      renderPanel();
    }
  }
}

export function setupEmsController() {
  if (windowListenersBound || typeof window === "undefined") return;
  windowListenersBound = true;
  window.addEventListener("ari:ems-controller-updated", () => {
    if (!state.open || state.actionBusy) return;
    if (refreshHook) requestUnifiedRefresh();
    else refreshStatus({force: true}).catch(() => {});
  });
  window.addEventListener("ari:measurement-cycle", () => {
    if (state.open) renderOverview();
  });
  window.addEventListener("ari:control-command-completed", event => {
    const detail = event?.detail || {};
    if (state.pendingControlTransition &&
        detail.deviceId === state.pendingControlDevice &&
        detail.verified === false) {
      state.pendingControlTransition = null;
      state.pendingControlDevice = null;
    }
  });
  if (typeof MutationObserver !== "undefined") {
    const observer = new MutationObserver(() => {
      if (state.open) renderOverview();
    });
    for (const id of ["quality-state", "settings-summary"]) {
      const node = document.getElementById(id);
      if (node) observer.observe(node, {childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["title"]});
    }
  }
  const legacyOpen = document.getElementById("ems-controller-open");
  if (legacyOpen) {
    legacyOpen.addEventListener("click", () => {
      const panel = document.getElementById("inverter-control-panel");
      if (panel?.hidden) document.getElementById("control-open")?.click();
    });
  }
}
