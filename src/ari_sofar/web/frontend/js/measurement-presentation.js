// Centralized measurement origin and qualification presentation.
//
// Quantity identity is still visualised only through color-semantics.js. This
// module adds two independent, restrained annotations:
//   origin:      directly reported vs calculated by ARI SOFAR Monitor
//   qualification: diagnostic/unvalidated source, explicit estimate, unavailable
// It never calculates or changes a measurement value and never infers origin
// from display labels or numerical values; it consumes authoritative backend /
// stored evidence metadata only.

export const INDICATOR_SYMBOL = Object.freeze({
  calculated: "*",
  qualified: "†",
  estimated: "≈",
  unavailable: "—",
});

export const INDICATOR_LEGEND = Object.freeze([
  Object.freeze({symbol: INDICATOR_SYMBOL.calculated,
    label: "Calculated by ARI SOFAR Monitor"}),
  Object.freeze({symbol: INDICATOR_SYMBOL.qualified,
    label: "Diagnostic or unvalidated source or direction"}),
  Object.freeze({symbol: INDICATOR_SYMBOL.estimated,
    label: "Estimated from an explicit assumption"}),
  Object.freeze({symbol: INDICATOR_SYMBOL.unavailable,
    label: "Unavailable measurement"}),
]);

export const DIRECTION_QUALIFICATION_TEXT =
  "Active-power direction unvalidated: native sign is preserved, but the " +
  "measurement direction is not independently validated; directional colors withheld";

const UNVALIDATED_STATUSES = new Set([
  "candidate", "documented_unverified", "unvalidated", "unverified",
  "legacy_unknown", "documented_candidate",
]);

export function isCalculatedMeasurement(measurement) {
  if (!measurement || typeof measurement !== "object") return false;
  if (measurement.calculated === false ||
      measurement.calculation_origin === "estimated") return false;
  if (measurement.calculated === true) return true;
  if (measurement.semantic_status === "calculated") return true;
  if (measurement.calculation_origin === "calculated") return true;
  if (measurement.derivation && typeof measurement.derivation === "object" &&
      (measurement.derivation.formula || measurement.derivation.sources))
    return true;
  // Backend derived objects carry explicit source identities and no stored
  // measurement id when presented directly (e.g. quadrant readouts).
  if (Array.isArray(measurement.sources) && measurement.sources.length > 0 &&
      measurement.source !== "diagnostic" && measurement.measurement_id == null &&
      measurement.calculated !== false)
    return true;
  return false;
}

export function qualificationKind(measurement) {
  if (!measurement || typeof measurement !== "object") return null;
  if (measurement.source === "diagnostic" ||
      measurement.diagnostic_kind === "diagnostic") return "diagnostic";
  if (measurement.diagnostic_display === true ||
      measurement.basis === "diagnostic_mask_unsupported_phase_active_power")
    return "diagnostic";
  if (measurement.diagnostic_only === true ||
      measurement.not_calculation_eligible === true) return "diagnostic";
  if (measurement.capability_status === "unknown") return "capability_unknown";
  if (measurement.source_qualified === true ||
      measurement.derivation?.source_qualified === true ||
      sourceQualifications(measurement).some(item =>
        item && (item.qualified === true || item.qualification)))
    return "source_qualified";
  if (typeof measurement.semantic_status === "string" &&
      UNVALIDATED_STATUSES.has(measurement.semantic_status)) return "unvalidated";
  if (typeof measurement.validation_status === "string" &&
      UNVALIDATED_STATUSES.has(measurement.validation_status)) return "unvalidated";
  return null;
}

export function isQualifiedMeasurement(measurement) {
  return Boolean(qualificationKind(measurement));
}

export function isEstimatedMeasurement(measurement) {
  if (!measurement || typeof measurement !== "object") return false;
  return measurement.estimated === true ||
    measurement.estimated_quantity === true ||
    measurement.estimation != null ||
    measurement.validation_status === "estimated" ||
    measurement.derivation?.estimated === true ||
    measurement.derivation?.validation_status === "estimated";
}

export function isUnavailableMeasurement(measurement, {valueText} = {}) {
  if (valueText === "—") return true;
  if (!measurement) return true;
  if (measurement.unavailable === true) return true;
  if (measurement.value === null || measurement.value === undefined) return true;
  if (typeof measurement.value === "number" && !Number.isFinite(measurement.value))
    return true;
  if (measurement.capability_status === "unsupported" &&
      !measurement.diagnostic_display && !measurement.diagnostic_only)
    return true;
  return false;
}

const hexAddress = value => value == null ? null :
  `0x${Number(value).toString(16).toUpperCase().padStart(4, "0")}`;

function lookupSource(source, lookup) {
  if (!source || typeof source !== "object" || !lookup) return null;
  if (lookup instanceof Map)
    return lookup.get(source.measurement_id) ||
      (source.name ? lookup.get(source.name) : null) || null;
  if (typeof lookup === "object")
    return lookup[source.measurement_id] || (source.name ? lookup[source.name] : null) || null;
  return null;
}

export function formatSourceMeasurement(source, lookup) {
  if (source === null || source === undefined) return "—";
  if (typeof source === "string" || typeof source === "number") return String(source);
  const resolved = lookupSource(source, lookup);
  const name = source.name || resolved?.name || source.channel;
  const address = source.raw_address ?? resolved?.raw_address ??
    source.register ?? resolved?.register;
  const at = source.response_received_at || source.observed_at ||
    resolved?.response_received_at || resolved?.observed_at;
  const value = source.value ?? resolved?.value;
  const unit = source.unit ?? resolved?.unit ?? "";
  const pieces = [];
  if (name) pieces.push(name);
  else if (source.measurement_id != null)
    pieces.push(`measurement #${source.measurement_id}`);
  else if (source.block_id != null) pieces.push(`block #${source.block_id}`);
  if (address != null) pieces.push(hexAddress(address));
  if (at) pieces.push(at);
  if (value != null && Number.isFinite(Number(value)) && name)
    pieces.push(`value ${value}${unit ? ` ${unit}` : ""}`);
  if (source.measurement_id != null && !name)
    pieces.push(`id ${source.measurement_id}`);
  return pieces.join(" · ") || JSON.stringify(source);
}

export function calculationSources(measurement) {
  if (!measurement || typeof measurement !== "object") return [];
  if (Array.isArray(measurement.sources)) return measurement.sources;
  if (Array.isArray(measurement.derivation?.sources))
    return measurement.derivation.sources;
  return [];
}

export function calculationFormula(measurement) {
  return measurement?.formula || measurement?.derivation?.formula || null;
}

export function calculationAssumption(measurement) {
  return measurement?.assumption || measurement?.derivation?.assumption || null;
}

export function calculationSourceLocation(measurement) {
  return measurement?.source_location ||
    measurement?.derivation?.source_location || null;
}

export function calculationQuantity(measurement) {
  return measurement?.quantity || measurement?.derivation?.quantity || null;
}

export function calculationLocation(measurement) {
  return measurement?.location || measurement?.derivation?.location || null;
}

export function calculationVersion(measurement) {
  return measurement?.calculation_version ||
    measurement?.derivation?.calculation_version || null;
}

export function estimateStatus(measurement) {
  return measurement?.estimate_status ||
    measurement?.derivation?.estimate_status || null;
}

export function topologyApplicability(measurement) {
  return measurement?.topology_applicability ||
    measurement?.derivation?.topology_applicability || null;
}

export function sourceQualifications(measurement) {
  if (!measurement || typeof measurement !== "object") return [];
  if (Array.isArray(measurement.source_qualifications))
    return measurement.source_qualifications;
  if (Array.isArray(measurement.derivation?.source_qualifications))
    return measurement.derivation.source_qualifications;
  return [];
}

export function sourceQualificationText(measurement) {
  const items = sourceQualifications(measurement)
    .filter(item => item && (item.qualified === true || item.qualification));
  if (!items.length) return null;
  return items.map(item => {
    const name = item.name || item.channel || item.measurement_id || "source";
    const label = item.qualification || "qualified";
    return `${name} (${String(label).replaceAll("_", " ")})`;
  }).join("; ");
}

const WITHHELD_CATEGORY_TEXT = Object.freeze({
  missing_input: "missing required input data",
  unsupported_source: "unsupported source evidence",
  invalid_source: "invalid or non-finite source evidence",
  source_mismatch: "source measurements are not co-located in one recorded block",
  direct_voltage_precedence: "direct PCC voltage precedence",
  topology_restriction: "topology applicability restriction",
  stale_state: "stale operating-state information",
});

export function withheldReasonText(measurement) {
  if (!measurement || typeof measurement !== "object") return null;
  const reason = measurement.withheld_reason || measurement.derivation?.withheld_reason;
  const detail = measurement.withheld_detail || measurement.derivation?.withheld_detail;
  const category = measurement.withheld_category || measurement.derivation?.withheld_category;
  if (!reason && !detail && !category) return null;
  const label = category ? (WITHHELD_CATEGORY_TEXT[category] || category) : null;
  return [
    label,
    detail || reason,
    reason && detail && reason !== detail ? `reason ${reason}` : null,
  ].filter(Boolean).join(" · ");
}

export function calculationEligibility(measurement) {
  if (!measurement || typeof measurement !== "object") return null;
  if (measurement.calculation_eligibility)
    return measurement.calculation_eligibility;
  if (measurement.derivation?.calculation_eligibility)
    return measurement.derivation.calculation_eligibility;
  if (measurement.not_calculation_eligible || measurement.diagnostic_only ||
      measurement.derivation?.not_calculation_eligible ||
      measurement.derivation?.diagnostic_only)
    return "not_calculation_eligible";
  return null;
}

const ELIGIBILITY_TEXT = Object.freeze({
  calculation_eligible: "eligible calculation from co-located stored inputs",
  not_calculation_eligible:
    "diagnostic only; not eligible for qualified aggregates or energy integration",
  comparison_only_not_apparent_power:
    "comparison/diagnostic only; not interchangeable with RMS apparent power",
  documented_candidate_estimate_not_usable_energy:
    "documented candidate estimate; not usable energy and not a measured register",
  experimental_not_validated:
    "experimental estimate or reconstruction; not a directly measured quantity and not independently validated",
  experimental_calculation_not_validated:
    "experimental calculation from reported PCC evidence; not independently validated",
  display_only_not_calculation_eligible:
    "display-only geometric presentation; not a backend-calculated, exported or energy-eligible quantity",
});
export function qualificationDescription(measurement) {
  const kind = qualificationKind(measurement);
  if (!kind) return "";
  if (kind === "unvalidated_direction") return DIRECTION_QUALIFICATION_TEXT;
  if (measurement.diagnostic_display === true ||
      measurement.basis === "diagnostic_mask_unsupported_phase_active_power") {
    return "Diagnostic or unvalidated reported source: capability mask declares this " +
      "phase active-power register unsupported; value is retained for diagnostic " +
      "and arithmetic transparency only, not independently physically validated, " +
      "and excluded from production aggregates and energy integration";
  }
  if (measurement.diagnostic_only === true ||
      measurement.not_calculation_eligible === true) {
    return "Diagnostic calculation: depends on a diagnostically qualified active-power " +
      "input; not calculation-eligible for qualified aggregates or energy integration";
  }
  if (measurement.source === "diagnostic" || measurement.diagnostic_kind === "diagnostic") {
    return "Diagnostic stored evidence: reported by a separate diagnostic snapshot; " +
      "semantics remain documented/unvalidated and are not calculation-eligible";
  }
  if (kind === "source_qualified")
    return "Qualified source: inherits a diagnostic, capability-unknown or " +
      "unvalidated qualification from one or more source measurements";
  if (kind === "capability_unknown")
    return "Unvalidated source: capability support cannot be established from the stored response mask";
  if (kind === "unvalidated") {
    const status = measurement.semantic_status || measurement.validation_status;
    return `Unvalidated measurement source (${status}); definition/qualification remains provisional`;
  }
  return "";
}

export function measurementIndicator(measurement, options = {}) {
  const unavailable = isUnavailableMeasurement(measurement, options);
  const calculated = !unavailable && isCalculatedMeasurement(measurement);
  const directionUnvalidated = !unavailable && options.direction?.unvalidated === true;
  const qualified = !unavailable &&
    (isQualifiedMeasurement(measurement) || directionUnvalidated);
  const estimated = !unavailable && isEstimatedMeasurement(measurement);
  const symbols = unavailable ? "" :
    `${calculated ? INDICATOR_SYMBOL.calculated : ""}` +
    `${qualified ? INDICATOR_SYMBOL.qualified : ""}` +
    `${estimated ? INDICATOR_SYMBOL.estimated : ""}`;
  const displayOnly = measurement?.display_only === true;
  const origin = displayOnly ? "display_only" :
    calculated ? (estimated ? "calculated_estimate" : "calculated") :
    estimated ? "estimated" :
    qualified && (measurement?.source === "diagnostic" ||
      measurement?.diagnostic_kind === "diagnostic") ? "diagnostic" :
    "reported";
  const originLabel = displayOnly ?
    "Display-only geometric quantity (not backend-calculated evidence)" :
    calculated ?
    (estimated ? "Calculated by ARI SOFAR Monitor with an explicit estimation assumption" :
      "Calculated by ARI SOFAR Monitor") :
    estimated && !calculated ? "Estimated from an explicit assumption" :
    origin === "diagnostic" ? "Diagnostic stored observation" :
    "Directly reported measurement";
  const baseQualification = unavailable ? null : qualificationKind(measurement);
  const qualification = baseQualification ||
    (directionUnvalidated ? "unvalidated_direction" : null);
  const qualificationText = unavailable ? "" :
    [qualificationDescription(measurement),
      directionUnvalidated ? DIRECTION_QUALIFICATION_TEXT : null]
      .filter(Boolean).join("; ");
  const sourceLocation = calculationSourceLocation(measurement);
  const location = calculationLocation(measurement);
  const quantity = calculationQuantity(measurement);
  const version = calculationVersion(measurement);
  const estimationStatus = estimateStatus(measurement);
  const topology = topologyApplicability(measurement);
  const formula = calculationFormula(measurement);
  const assumption = calculationAssumption(measurement);
  const eligibility = calculationEligibility(measurement);
  const sources = calculationSources(measurement);
  const sourceText = sources.length ?
    sources.map(source => formatSourceMeasurement(source, options.sourceLookup)).join("; ") : "";
  const sourceQualification = sourceQualificationText(measurement);
  const lines = [];
  if (unavailable) {
    lines.push("Measurement origin: unavailable");
    lines.push("Unavailable measurement: no usable value in this context");
  } else {
    lines.push(`Measurement origin: ${originLabel}`);
    if (qualificationText) lines.push(`Qualification: ${qualificationText}`);
    if (estimated) lines.push(
      "Qualification: estimated quantity relying on an explicit assumption");
  }
  const withheld = withheldReasonText(measurement);
  if (withheld) lines.push(`Withheld reason: ${withheld}`);
  if (quantity) lines.push(`Calculation quantity: ${quantity}`);
  if (formula) lines.push(`Calculation formula: ${formula}`);
  if (location) lines.push(`Calculation location: ${location}`);
  if (sourceLocation) lines.push(`Source location: ${sourceLocation}`);
  if (sourceText) lines.push(`Source measurements: ${sourceText}`);
  if (sourceQualification) lines.push(`Source qualification: ${sourceQualification}`);
  if (assumption) lines.push(`Assumption: ${assumption}`);
  if (eligibility) lines.push(`Calculation eligibility: ${
    ELIGIBILITY_TEXT[eligibility] || eligibility}`);
  if (estimationStatus && estimationStatus !== "not_estimated")
    lines.push(`Estimate status: ${estimationStatus}`);
  if (topology && typeof topology === "object") {
    const status = topology.applicable === false ?
      `not applicable (${topology.reason || "restricted"})` :
      `applicable (${topology.reason || "applicable"})`;
    const topologyDetails = [
      status,
      topology.operating_state != null ? `operating state ${topology.operating_state}` : null,
      (topology.state_observed_at || topology.response_received_at) ?
        `state observed ${topology.state_observed_at || topology.response_received_at}` : null,
      topology.state_age_seconds != null ?
        `state age ${Number(topology.state_age_seconds).toFixed(3)} s` : null,
      topology.max_state_age_seconds != null ?
        `max age ${topology.max_state_age_seconds} s` : null,
      topology.state_relation ? `relation ${topology.state_relation}` : null,
      topology.note ? topology.note : null,
    ].filter(Boolean);
    lines.push(`Topology applicability: ${topologyDetails.join("; ")}`);
  }
  if (version) lines.push(`Calculation version: ${version}`);
  const eligibilityLabel = eligibility ?
    (ELIGIBILITY_TEXT[eligibility] || eligibility) : null;
  if (measurement?.p_exceeds_s)
    lines.push("Invalid/inconsistent calculation: P magnitude exceeds U·I; N withheld, not clamped");
  if (measurement?.outside_expected_range)
    lines.push("Inconsistent calculation: |PF| > 1 is preserved unchanged, not clamped");
  if (measurement?.capability_status === "unknown")
    lines.push("Capability: unknown in the stored response mask");
  const description = lines.join(". ") + (lines.length ? "." : "");
  const symbolLabels = [
    calculated ? "asterisk: calculated by ARI SOFAR Monitor" : null,
    qualified ? "dagger: diagnostic or unvalidated measurement source or direction" : null,
    estimated ? "approximately equal: estimated quantity relying on an explicit assumption" : null,
  ].filter(Boolean).join("; ");
  const accessibleLabel = [
    symbols ? `Indicator ${symbols}` : "",
    symbolLabels,
    description,
  ].filter(Boolean).join(". ");
  return {
    calculated, qualified, estimated, unavailable,
    qualification, qualificationText, origin, originLabel, symbols,
    formula, assumption, sourceLocation, location, quantity, version,
    estimateStatus: estimationStatus, sourceQualification, topology,
    eligibility, eligibilityLabel, sources, sourceText, withheld,
    description, accessibleLabel,
  };
}

export function applyMeasurementIndicator(host, measurement, options = {}) {
  if (!host) return null;
  let indicator = options.indicator ||
    [...host.children].find(child => child.classList.contains("measurement-indicator"));
  if (!indicator) {
    indicator = document.createElement("span");
    indicator.className = "measurement-indicator";
    (options.anchor || host).append(indicator);
  }
  const info = options.info || measurementIndicator(measurement, options);
  const tooltip = [options.prefix, info.description,
    options.suffix].filter(Boolean).join(options.separator || "; ");
  const stateKey = `${info.symbols}|${info.origin}|${
    info.qualification || ""}|${info.estimated}|${info.unavailable}`;
  const key = info.symbols ? `${stateKey}|${tooltip}` : stateKey;
  // The custom Viewer tooltip owns this element's hover/focus content; a
  // native title attribute would render a second browser tooltip.
  indicator.removeAttribute("title");
  if (indicator.dataset.indicatorKey !== key) {
    indicator.dataset.indicatorKey = key;
    indicator.textContent = info.symbols;
    indicator.classList.toggle("is-empty", !info.symbols);
    indicator.dataset.origin = info.origin;
    indicator.dataset.qualification = info.qualification || "";
    indicator.dataset.indicator = info.symbols;
    if (info.symbols) {
      indicator.removeAttribute("aria-hidden");
      indicator.setAttribute("tabindex", "0");
      indicator.setAttribute("role", "note");
      indicator.dataset.measurementTooltip = tooltip;
      indicator.setAttribute("aria-label", [
        options.prefix, info.accessibleLabel, options.suffix
      ].filter(Boolean).join(". "));
    } else {
      indicator.setAttribute("aria-hidden", "true");
      indicator.removeAttribute("tabindex");
      indicator.removeAttribute("role");
      indicator.removeAttribute("aria-label");
      delete indicator.dataset.measurementTooltip;
    }
  }
  return info;
}

let tooltipNode = null;
let tooltipTarget = null;
let tooltipBound = false;

function ensureTooltipNode() {
  if (tooltipNode && tooltipNode.isConnected) return tooltipNode;
  tooltipNode = document.createElement("div");
  tooltipNode.id = "measurement-origin-tooltip";
  tooltipNode.className = "measurement-origin-tooltip";
  tooltipNode.setAttribute("role", "tooltip");
  tooltipNode.hidden = true;
  document.body.append(tooltipNode);
  return tooltipNode;
}

function positionTooltip(target) {
  const node = ensureTooltipNode();
  const rect = target.getBoundingClientRect();
  node.style.left = "0px";
  node.style.top = "0px";
  const box = node.getBoundingClientRect();
  const width = Math.min(box.width, window.innerWidth - 16);
  let left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  let top = rect.bottom + 6;
  if (top + box.height > window.innerHeight - 8)
    top = Math.max(8, rect.top - box.height - 6);
  node.style.left = `${Math.round(left)}px`;
  node.style.top = `${Math.round(top)}px`;
}

function showOriginTooltip(target) {
  if (!target) return;
  const text = target.dataset.measurementTooltip || "";
  if (!text) return;
  const node = ensureTooltipNode();
  node.textContent = text.replace(/;\s+/g, "\n");
  node.hidden = false;
  tooltipTarget = target;
  target.setAttribute("aria-describedby", node.id);
  positionTooltip(target);
}

function hideOriginTooltip(target = null) {
  if (!tooltipTarget) return;
  if (target && target !== tooltipTarget) return;
  tooltipTarget.removeAttribute("aria-describedby");
  tooltipTarget = null;
  if (tooltipNode) tooltipNode.hidden = true;
}

function bindOriginTooltip() {
  if (tooltipBound) return;
  tooltipBound = true;
  document.addEventListener("mouseover", event => {
    const target = event.target.closest?.(".measurement-indicator:not(.is-empty)");
    if (target) showOriginTooltip(target);
  });
  document.addEventListener("mouseout", event => {
    const target = event.target.closest?.(".measurement-indicator:not(.is-empty)");
    if (target && !target.contains(event.relatedTarget)) hideOriginTooltip(target);
  });
  document.addEventListener("focusin", event => {
    const target = event.target.closest?.(".measurement-indicator:not(.is-empty)");
    if (target) showOriginTooltip(target);
  });
  document.addEventListener("focusout", event => {
    const target = event.target.closest?.(".measurement-indicator:not(.is-empty)");
    if (target) hideOriginTooltip(target);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && tooltipTarget) {
      event.preventDefault();
      event.stopPropagation();
      hideOriginTooltip();
    }
  });
  window.addEventListener("scroll", () => hideOriginTooltip(), true);
  window.addEventListener("resize", () => hideOriginTooltip());
}

export function setupMeasurementPresentation() {
  bindOriginTooltip();
  const legend = document.getElementById("measurement-indicator-legend");
  if (legend && !legend.childElementCount) {
    legend.setAttribute("aria-label", "Measurement indicator legend");
    for (const item of INDICATOR_LEGEND) {
      const entry = document.createElement("span");
      entry.className = "measurement-legend-item";
      const symbol = document.createElement("b");
      symbol.className = "measurement-legend-symbol";
      symbol.textContent = item.symbol;
      symbol.setAttribute("aria-hidden", "true");
      entry.append(symbol, document.createTextNode(` ${item.label}`));
      legend.append(entry);
    }
  }
}
