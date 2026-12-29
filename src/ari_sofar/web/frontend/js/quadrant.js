// Plot geometry is display-only. Signed Q comes exclusively from the reported
// register; unsigned inverter N cannot establish an angle or a quadrant.
import {byName, signed} from "./measurements.js";
import {COLORS} from "./history-config.js";
import {activePowerDirection, electricalPresentation,
  applyElectricalValue} from "./color-semantics.js";
import {isPanelFocused, isPanelContentHidden} from "./workspace.js";
import {applyMeasurementIndicator, measurementIndicator}
  from "./measurement-presentation.js";

const SVG = "http://www.w3.org/2000/svg";
const shape = (tag, attrs, text) => {
  const el = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  if (text !== undefined) el.textContent = text;
  return el;
};
const supportLabel = value => value === true ? "supported" :
  value === false ? "unsupported" : "unknown";
// P and Q register scales are 10 W/var per word; five increments remain legible.
const MIN_AUTO_LIMIT = 50;
let automaticKey = "", previousLimit = null, quietCycles = 0;
function niceLimit(peak) {
  const wanted = Math.max(MIN_AUTO_LIMIT, peak * 1.15);
  const magnitude = 10 ** Math.floor(Math.log10(wanted));
  const scaled = wanted / magnitude;
  return (scaled <= 1 ? 1 : scaled <= 2 ? 2 : scaled <= 5 ? 5 : 10) * magnitude;
}
function axisLimit(peak, key, complete) {
  if (key !== automaticKey) {
    automaticKey = key; previousLimit = null; quietCycles = 0;
  }
  if (previousLimit === null || peak > previousLimit * .88) {
    previousLimit = niceLimit(peak);
    quietCycles = 0;
  } else if (complete && peak < previousLimit * .28) {
    if (++quietCycles >= 3) {
      previousLimit = niceLimit(peak);
      quietCycles = 0;
    }
  } else quietCycles = 0;
  return previousLimit;
}
const tick = value => Number(value.toPrecision(4)).toString();
let latestSnapshot = null;
let quadrantSetup = false;
let quadrantObserver = null;
let quadrantResizeFrame = null;
let lastQuadrantKey = "";
function quadrantGeometry(svg) {
  const focused = isPanelFocused("quadrant");
  if (!focused) {
    return {focused, width: 470, height: 430, cx: 215, cy: 195,
      radius: 145, viewBox: "0 0 470 430"};
  }
  const box = svg.getBoundingClientRect?.();
  const width = Math.max(320, box?.width || svg.clientWidth || 470);
  const height = Math.max(280, box?.height || svg.clientHeight || 430);
  const padLeft = 68, padRight = 28, padTop = 38, padBottom = 38;
  const availableWidth = Math.max(180, width - padLeft - padRight);
  const availableHeight = Math.max(180, height - padTop - padBottom);
  const radius = Math.max(90, Math.min(availableWidth, availableHeight) / 2);
  const cx = padLeft + availableWidth / 2;
  const cy = padTop + availableHeight / 2;
  return {focused, width, height, cx, cy, radius,
    viewBox: `0 0 ${width} ${height}`};
}
function scheduleQuadrantResize() {
  if (quadrantResizeFrame !== null) return;
  quadrantResizeFrame = requestAnimationFrame(() => {
    quadrantResizeFrame = null;
    const svg = document.getElementById("pq-plot");
    if (!svg || isPanelContentHidden("quadrant")) return;
    const focused = isPanelFocused("quadrant");
    const width = Math.round(svg.clientWidth), height = Math.round(svg.clientHeight);
    if (!width || !height) return;
    const key = focused ? `focused:${width}x${height}` : "normal";
    if (key === lastQuadrantKey) return;
    lastQuadrantKey = key;
    renderQuadrant(latestSnapshot);
  });
}
export function setupQuadrantResize() {
  if (quadrantSetup) return;
  quadrantSetup = true;
  const svg = document.getElementById("pq-plot");
  if (typeof ResizeObserver !== "undefined" && !quadrantObserver) {
    quadrantObserver = new ResizeObserver(scheduleQuadrantResize);
    quadrantObserver.observe(svg);
  }
  window.addEventListener("resize", scheduleQuadrantResize);
}

// Selected quadrant point, phase and P/Q, using the same stored channels and
// capability rules as the plot. Used for the collapsed panel summary.
export function quadrantSummary(snapshot) {
  const location = document.getElementById("pq-location")?.value || "inverter";
  const phase = ["l1", "l2", "l3", "total"].find(p =>
    document.getElementById(`show-${p}`)?.checked) || "total";
  const map = byName(snapshot);
  const cap = snapshot?.ac_capability;
  const supported = id => cap?.available ?
    cap.registers?.find(r => r.measurement_id === id)?.supported === true : false;
  const p = map.get(`${location}_active_power_${phase}`) || null;
  const candidate = map.get(`${location}_reactive_power_${phase}`) || null;
  return {location, phase, p,
    q: candidate && supported(candidate.name) ? candidate : null};
}

export function renderQuadrant(snapshot) {
  latestSnapshot = snapshot;
  const svg = document.getElementById("pq-plot");
  svg.replaceChildren();
  const geometry = quadrantGeometry(svg);
  lastQuadrantKey = geometry.focused
    ? `focused:${Math.round(geometry.width)}x${Math.round(geometry.height)}` : "normal";
  svg.setAttribute("viewBox", geometry.viewBox);
  svg.dataset.plotWidth = String(geometry.radius * 2);
  svg.dataset.plotHeight = String(geometry.radius * 2);
  svg.dataset.originX = String(geometry.cx);
  svg.dataset.originY = String(geometry.cy);
  svg.dataset.radius = String(geometry.radius);
  const location = document.getElementById("pq-location").value;
  const phase = ["l1", "l2", "l3", "total"].find(p =>
    document.getElementById(`show-${p}`).checked) || "total";
  svg.dataset.location = location;
  svg.dataset.phase = phase;
  const map = byName(snapshot);
  const cap = snapshot?.ac_capability;
  const capability = id => cap?.available ?
    cap.registers?.find(r => r.measurement_id === id)?.supported ?? null : null;
  const p = map.get(`${location}_active_power_${phase}`);
  const pStatus = capability(p?.name);
  const pPresentation = p ? {
    ...p,
    capability_status: pStatus == null ? p.capability_status :
      (pStatus ? "supported" : "unsupported"),
    diagnostic_display: Boolean(pStatus === false &&
      /^inverter_active_power_l[123]$/.test(p.name || "")),
  } : null;
  const q = map.get(`${location}_reactive_power_${phase}`);
  const qStatus = capability(`${location}_reactive_power_${phase}`);
  const qPresentation = q ? {
    ...q,
    capability_status: qStatus == null ? q.capability_status :
      (qStatus ? "supported" : "unsupported"),
  } : null;
  const validQ = Boolean(q && qStatus === true);
  const derived = snapshot?.derived || {};
  const wrapDerived = raw => raw ? {...raw,
    calculated: raw.calculated !== false,
    semantic_status: raw.semantic_status ||
      (raw.calculated === false ? "estimated" : "calculated")} : null;
  const nRaw = phase !== "total" ? derived[
    location === "inverter" ? `inverter_non_active_power_${phase}` :
      `pcc_non_active_power_${phase}`] : null;
  const n = wrapDerived(nRaw);
  const sReported = phase === "total" ? map.get(`${location}_apparent_power_total_reported`) : null;
  const sDerived = phase !== "total" ? derived[
    location === "inverter" ? `inverter_apparent_power_${phase}` :
      `pcc_apparent_power_${phase}`] : null;
  const s = sReported && capability(sReported.name) === false ? null : phase === "total" ? sReported :
    wrapDerived(sDerived);
  const pfReported = location === "pcc" && phase !== "total" ?
    map.get(`pcc_power_factor_${phase}`) : location === "inverter" && phase === "total" ?
      map.get("power_factor_total_reported") : null;
  const pfDerived = phase !== "total" ? derived[
    location === "inverter" ? `inverter_calculated_pf_${phase}` :
      `pcc_calculated_pf_${phase}`] : null;
  const pfReportedValid = pfReported &&
    (!pfReported.name || capability(pfReported.name) !== false) ? pfReported : null;
  const pf = pfReportedValid || wrapDerived(pfDerived);
  const validPf = pf;
  const qMagnitude = phase !== "total" ? wrapDerived(derived[
    location === "inverter" ? `inverter_estimated_reactive_power_${phase}` :
      `pcc_estimated_reactive_power_${phase}`]) : null;
  const voltageEstimate = location === "pcc" && phase !== "total" ?
    (derived[`pcc_voltage_estimated_${phase}`] ?
      wrapDerived(derived[`pcc_voltage_estimated_${phase}`]) :
      map.get(`pcc_voltage_${phase}`) || null) : null;
  const requested = Number(document.getElementById("pq-scale").value);
  const peak = Math.max(Math.abs(p?.value ?? 0), p && validQ ? Math.abs(q.value) : 0);
  const limit = requested > 0 && Number.isFinite(requested) ?
    requested : axisLimit(peak, `${snapshot?.device_id || ""}/${location}/${phase}`,
      Boolean(p && validQ));
  const {cx, cy, radius} = geometry;
  const line = (x1, y1, x2, y2, klass) => {
    const node = shape("line", {x1, y1, x2, y2, class: klass});
    svg.append(node);
    return node;
  };
  const text = (x, y, value, klass = "plot-label", anchor = "start") =>
    svg.append(shape("text", {x, y, class: klass, "text-anchor": anchor}, value));
  for (const fraction of [-1, -.5, .5, 1]) {
    const position = fraction * radius;
    line(cx + position, cy - radius, cx + position, cy + radius, "plot-grid");
    line(cx - radius, cy - position, cx + radius, cy - position, "plot-grid");
    text(cx + position, cy + radius + 19, tick(fraction * limit), "plot-tick", "middle");
    text(cx - radius - 7, cy - position + 4, tick(fraction * limit), "plot-tick", "end");
  }
  line(cx - radius, cy, cx + radius, cy, "plot-axis");
  line(cx, cy - radius, cx, cy + radius, "plot-axis");
  text(cx, cy + radius + 19, "0", "plot-tick", "middle");
  text(geometry.focused ? cx + radius : 410, cy - 9, "P (W)", "plot-label", "end");
  text(cx + 9, geometry.focused ? cy - radius - 12 : 29, "Q (var)");
  for (const [x, y, label] of [
    [cx + radius * 0.517, cy - radius * 0.531, "Q1"],
    [cx - radius * 0.621, cy - radius * 0.531, "Q2"],
    [cx - radius * 0.621, cy + radius * 0.607, "Q3"],
    [cx + radius * 0.517, cy + radius * 0.607, "Q4"],
  ]) text(x, y, label, "plot-quadrant");

  const legend = document.getElementById("pq-legend");
  legend.replaceChildren();
  const notice = document.createElement("span");
  notice.className = "plot-note";
  const magnitudeNotice = qMagnitude && qMagnitude.value != null ?
    " Estimated |Q| magnitude is shown numerically only; no signed vector is drawn." : "";
  const pccUnvalidated = location === "pcc";
  if (!p) notice.textContent = "Active power unavailable — see register diagnostics.";
  else if (!validQ) notice.textContent =
    "Signed reactive power unavailable — see register diagnostics. P axis only; no physical quadrant." +
    magnitudeNotice;
  else notice.textContent = `${location === "pcc" ? "Grid (PCC)" : "Inverter AC"} ${phase.toUpperCase()} · Reported P / Q` +
    (pccUnvalidated ? " · PCC direction unvalidated (neutral P)" : "");
  notice.title = [q ? `raw words: ${JSON.stringify(q.raw_words)}; Q capability: ${supportLabel(qStatus)}` :
    "No reported Q in this completed cycle",
    pccUnvalidated ? (p ? activePowerDirection(p.name || `${location}_active_power_${phase}`, p.value).qualification : null) : null]
    .filter(Boolean).join("; ");
  legend.append(notice);

  if (p) {
    // Clip only plot geometry to the axes; the readout retains the original values.
    const x = cx + Math.max(-1, Math.min(1, p.value / limit)) * radius;
    const y = validQ ? cy - Math.max(-1, Math.min(1, q.value / limit)) * radius : cy;
    const pDirection = activePowerDirection(
      p.name || `${location}_active_power_${phase}`, p.value);
    // Horizontal active-power component: directional colors only where the
    // boundary direction is established; unvalidated PCC stays neutral.
    const pComponent = line(cx, cy, x, cy, "plot-p-component");
    pComponent.setAttribute("stroke", `var(${pDirection.token})`);
    pComponent.setAttribute("data-direction", pDirection.state);
    if (validQ) {
      const qComponent = line(x, cy, x, y, "plot-q-component");
      qComponent.setAttribute("stroke", "var(--electrical-reactive)");
      qComponent.setAttribute("data-quantity", "reactive");
      const qProjection = line(cx, y, x, y, "plot-q-projection");
      qProjection.setAttribute("stroke", "var(--plot-axis)");
    }
    // Resultant vector keeps selected channel identity color.
    const resultant = line(cx, cy, x, y, validQ ? "vector" : "active-only");
    resultant.setAttribute("stroke", COLORS[phase]);
    resultant.setAttribute("data-phase", phase);
    if (validQ) {
      const phi = Math.atan2(q.value, p.value) * 180 / Math.PI;
      const angleRadius = Math.max(22, Math.min(54, radius * 0.28));
      const radians = phi * Math.PI / 180;
      const sx = cx + angleRadius, sy = cy;
      const ex = cx + angleRadius * Math.cos(radians);
      const ey = cy - angleRadius * Math.sin(radians);
      const arc = shape("path", {
        d: `M ${sx} ${sy} A ${angleRadius} ${angleRadius} 0 0 ${phi < 0 ? 1 : 0} ${ex} ${ey}`,
        class: "plot-angle-arc",
      });
      arc.setAttribute("stroke", "var(--plot-angle)");
      svg.append(arc);
      const mid = radians / 2;
      const lx = Math.max(cx - radius + 12, Math.min(cx + radius - 12,
        cx + (angleRadius + 12) * Math.cos(mid)));
      const ly = Math.max(cy - radius + 12, Math.min(cy + radius - 12,
        cy - (angleRadius + 12) * Math.sin(mid)));
      svg.append(shape("text", {
        x: lx, y: ly, class: "plot-angle-label", "text-anchor": "middle",
      }, "φPQ"));
    }
    svg.append(shape("circle", {cx: x, cy: y, r: 6, fill: COLORS[phase],
      class: validQ ? "vector-endpoint" : "active-endpoint",
      "data-phase": phase}));
    if (!validQ)
      text(Math.max(cx - radius + 4, Math.min(cx + radius - 44, x + 8)),
        cy - 9, "P only", "plot-label");
    if (Math.abs(p.value) > limit || validQ && Math.abs(q.value) > limit)
      text(geometry.focused ? Math.max(8, cx - radius) : 12,
        geometry.focused ? Math.max(12, cy - radius - 12) : 38,
        "Outside axis range · values unchanged", "plot-label");
  }

  const info = document.getElementById("pq-calculations");
  info.replaceChildren();
  const readout = (label, value, evidence, {
    rawValue = null, measurement = null, name = "", quantity = null, stale = false,
  } = {}) => {
    const row = document.createElement("span");
    const title = document.createElement("b");
    title.textContent = label;
    const number = document.createElement("strong");
    number.textContent = value;
    const presentation = electricalPresentation(name || label, rawValue, measurement, {
      valueText: value, quantity, stale,
    });
    applyElectricalValue(number, presentation);
    row.dataset.quantity = presentation.quantity;
    if (presentation.boundary) row.dataset.powerBoundary = presentation.boundary;
    if (presentation.direction) {
      row.dataset.direction = presentation.direction.state;
      row.dataset.directionUnvalidated = presentation.direction.unvalidated ? "true" : "false";
      number.dataset.sign = presentation.direction.arithmeticSign || "";
    }
    let indicatorInfo = null;
    if (measurement) {
      indicatorInfo = measurementIndicator(measurement, {
        valueText: value, direction: presentation.direction,
      });
      const indicator = document.createElement("sup");
      indicator.className = "measurement-indicator";
      number.append(indicator);
      applyMeasurementIndicator(number, measurement, {
        indicator, info: indicatorInfo, prefix: evidence, separator: "; "});
    }
    row.dataset.title = [evidence,
      presentation.direction ?
        presentation.direction.accessibleLabel : null,
      indicatorInfo?.description].filter(Boolean).join("; ");
    row.append(title, number);
    info.append(row);
  };
  readout("Measurement point", location === "pcc" ? "PCC" : "Inverter AC");
  readout("Phase", phase.toUpperCase());
  readout("Active power (P)", p ? `${signed(p.value)} W` : "—", "Reported register", {
    rawValue: p?.value, measurement: pPresentation,
    name: `${location}_active_power_${phase}`,
  });
  readout("Reactive power (Q)", validQ ? `${signed(q.value)} var` : "—",
    q ? `capability ${supportLabel(qStatus)}; original words ${JSON.stringify(q.raw_words)}` : "not acquired", {
      rawValue: validQ ? q.value : null, measurement: qPresentation,
      name: `${location}_reactive_power_${phase}`,
    });
  readout("Apparent power (S)",
    s ? `${s.value.toFixed(1)} VA` : "—",
    s?.sources ? "Calculated from inverter U and I" : "Reported register when available", {
      rawValue: s?.value ?? null, measurement: s,
      name: s?.name || `${location}_apparent_power_${phase}`,
    });
  const angleMeta = p && validQ ? {
    // Display-only geometric quantity derived in the browser from reported
    // Q/P; it is not a backend-calculated, exported or energy-eligible
    // quantity and carries no backend calculation version.
    display_only: true, calculated: true,
    value: Math.atan2(q.value, p.value) * 180 / Math.PI,
    formula: "angle = atan2(Q, P) · display-only geometry",
    source_location: `${location === "pcc" ? "Grid (PCC)" : "Inverter AC"} ${phase.toUpperCase()}`,
    assumption: "Display-only geometric angle from reported Q and P; not a measured voltage-current phase angle and not a backend calculation-eligible quantity",
    calculation_eligibility: "display_only_not_calculation_eligible",
    sources: [pPresentation, qPresentation].filter(Boolean).map(item => ({
      name: item.name, raw_address: item.raw_address,
      response_received_at: item.response_received_at,
      value: item.value, unit: item.unit})),
    ...(pPresentation?.diagnostic_display ? {diagnostic_only: true} : {}),
  } : null;
  readout("Nonactive power (N)",
    n?.value != null ? `${n.value.toFixed(1)} VA` : "—",
    n?.assumption || "No co-located calculation", {
      rawValue: n?.value ?? null, measurement: n,
      name: `${location}_non_active_power_${phase}`, quantity: "apparent",
    });
  readout("Estimated |Q|",
    qMagnitude?.value != null ? `${qMagnitude.value.toFixed(1)} var` : "—",
    qMagnitude?.assumption ||
      "No phase-resolved estimated reactive magnitude; no total magnitude is inferred", {
      rawValue: qMagnitude?.value ?? null, measurement: qMagnitude,
      name: `${location}_estimated_reactive_power_${phase}`, quantity: "reactive",
    });
  if (location === "pcc") {
    readout("Estimated PCC voltage",
      voltageEstimate?.value != null ? `${voltageEstimate.value.toFixed(1)} V` : "—",
      voltageEstimate?.assumption ||
        "Experimental PCC voltage estimate unavailable or applicability not established", {
        rawValue: voltageEstimate?.value ?? null, measurement: voltageEstimate,
        name: `pcc_voltage_estimated_${phase}`,
      });
  }
  readout("Power factor (PF)",
    validPf ? validPf.value.toFixed(3) : "—",
    pf?.sources ? "Calculated P/S; not directly reported" : "Reported register when available", {
      rawValue: validPf?.value ?? null, measurement: validPf,
      name: validPf?.name || `${location}_calculated_pf_${phase}`,
    });
  const angleValue = p && validQ && (p.value !== 0 || q.value !== 0) ?
    Math.atan2(q.value, p.value) * 180 / Math.PI : null;
  readout("Power vector angle",
    angleValue != null ? `${angleValue.toFixed(1)}°` : "—",
    "Display-only atan2(reported Q, reported P) geometry; not a measured voltage-current phase angle or backend-exported calculation", {
      rawValue: angleValue, measurement: angleMeta,
      name: "apparent_power_angle", quantity: "apparent",
    });
  readout("Operating quadrant", !p || !validQ ? "—" :
    p.value === 0 && q.value === 0 ? "Origin" :
    p.value === 0 ? q.value > 0 ? "+Q axis" : "−Q axis" :
    q.value === 0 ? p.value > 0 ? "+P axis" : "−P axis" :
    `Q${p.value > 0 ? q.value > 0 ? 1 : 4 : q.value > 0 ? 2 : 3}`,
    "Signed reported P/Q quadrant classification", {quantity: "apparent"});

  const diagnostics = document.getElementById("pq-diagnostics");
  diagnostics.replaceChildren();
  diagnostics.textContent = `Q register: ${q ? `0x${q.raw_address.toString(16).toUpperCase()}` : "not acquired"} · ` +
    `capability: ${supportLabel(qStatus)} · raw words: ${q ? JSON.stringify(q.raw_words) : "none"} · ` +
    `decoder: ${q?.decoder_version || "none"} · catalogue: ${q ? `${q.catalogue_id}@${q.catalogue_version}` : "none"} · ` +
    `semantics: ${q?.semantic_status || "unavailable"} · ` +
    `P/Q/S comparison: ${location === "inverter" && phase === "total" ?
      JSON.stringify(snapshot?.derived?.inverter_total_power_triangle || "unavailable") : "not applicable"}`;
}
