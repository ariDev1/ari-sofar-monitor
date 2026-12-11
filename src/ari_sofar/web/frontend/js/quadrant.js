import {byName, signed} from "./measurements.js";
import {COLORS} from "./history-config.js";
const SVG = "http://www.w3.org/2000/svg";
const shape = (tag, attributes, label) => {
  const el = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  if (label !== undefined) el.textContent = label;
  return el;
}
function line(svg, x1, y1, x2, y2, className = "plot-axis") {
  svg.append(shape("line", {x1, y1, x2, y2, class: className}));
}
function label(svg, x, y, value, className = "plot-label") {
  svg.append(shape("text", {x, y, class: className}, value));
};
const maskText = support => support === true ? "SUPPORTED" :
  support === false ? "UNSUPPORTED" : "NOT ACQUIRED";

// Render per-phase rows for one electrical location (inverter or PCC)
function renderPhaseCalculations(table, phase, map, location, snapshot,
                                 supportFor, getQId, getNId, getPfId) {
  const q = map.get(getQId(phase));
  const n = location === "inverter" ? snapshot?.derived?.[getNId(phase)] : null;
  const pf = location === "inverter" ? snapshot?.derived?.[getPfId(phase)] :
    map.get(`pcc_power_factor_${phase}`);
  const qSupport = supportFor(getQId(phase));
  const row = document.createElement("div");
  row.className = "pq-calc-row";
  if (qSupport === true && n?.classification === "reported_zero_with_material_n")
    row.classList.add("pq-warning");
  row.append(
    Object.assign(document.createElement("span"), {textContent: phase.toUpperCase()}),
    Object.assign(document.createElement("span"), {
        textContent: q ? `${signed(q.value)} var${qSupport === false ? " (UNSUPPORTED)" : ""}` : "—",
      title: q ? `raw words: ${JSON.stringify(q.raw_words)}` : "not acquired"}),
    Object.assign(document.createElement("span"), {
      textContent: n?.value === null ? "WITHHELD (P>U·I)" :
        n ? `${n.value.toFixed(1)} VA` : "—",
      title: n?.assumption || "no same-block U/I/P"}),
    Object.assign(document.createElement("span"), {
      textContent: pf ? pf.value.toFixed(3) : "—",
      title: pf ? (location === "inverter" ? "Calculated inverter P/S" :
        `Reported PCC PF; raw words: ${JSON.stringify(pf.raw_words)}`) : "unavailable"}),
    Object.assign(document.createElement("span"), {
      textContent: maskText(qSupport),
      className: qSupport === false ? "pq-warning" : ""}));
  table.append(row);
}

// Render total row for one electrical location
function renderTotalCalculations(table, map, location, snapshot,
                                 supportFor, getQId, getNId, getPfId) {
  const totalQ = map.get(getQId("total"));
  const totalS = map.get(`${location}_apparent_power_total_reported`);
  const triangle = location === "inverter" ?
    snapshot?.derived?.inverter_total_power_triangle : null;
  const totalRow = document.createElement("div");
  totalRow.className = "pq-calc-row pq-total";
  totalRow.append(
    Object.assign(document.createElement("span"), {textContent: "TOTAL"}),
    Object.assign(document.createElement("span"), {
      textContent: totalQ ? `${signed(totalQ.value)} var${supportFor(getQId("total")) === false ? " (UNSUPPORTED)" : ""}` : "—"}),
    Object.assign(document.createElement("span"), {
      textContent: totalS ? `S ${signed(totalS.value)} VA` : "N unavailable"}),
    Object.assign(document.createElement("span"), {
      textContent: triangle ? `ΔS ${triangle.difference_va.toFixed(1)} VA` : "—"}),
    Object.assign(document.createElement("span"), {
      textContent: maskText(supportFor(getQId("total"))),
      className: supportFor(getQId("total")) === false ? "pq-warning" : ""}));
  table.append(totalRow);
  if (triangle?.reported_s_zero_with_nonzero_p) {
    const warning = document.createElement("div");
    warning.className = "plot-note";
    warning.textContent = "TOTAL S REPORTED ZERO WITH NONZERO P · NO RECONCILIATION APPLIED";
    table.append(warning);
  }
}

export function renderQuadrant(snapshot) {
  const svg = document.getElementById("pq-plot");
  svg.replaceChildren();
  const map = byName(snapshot), location = document.getElementById("pq-location").value;
  const capability = snapshot?.ac_capability;
  const supportFor = id => capability?.available
    ? capability.registers?.find(r => r.measurement_id === id)?.supported ?? null : null;

  // —— Vector legend: one entry per visible phase, for the selected location ———
  const vectors = ["l1", "l2", "l3", "total"].map(phase => ({
    phase, p: map.get(`${location}_active_power_${phase}`),
    q: map.get(`${location}_reactive_power_${phase}`),
    support: supportFor(`${location}_reactive_power_${phase}`),
  })).filter(v => v.p && v.q && document.getElementById(`show-${v.phase}`).checked);
  // Unsupported decoded words remain visible in the legend, but cannot form a
  // physical vector. Unknown capability is shown as provisional, not supported.
  const drawable = vectors.filter(v => v.support !== false);

  // Scale geometry, not evidence. One common scale across all visible vectors.
  const peak = Math.max(1, ...drawable.flatMap(v => [Math.abs(v.p.value), Math.abs(v.q.value)]));
  const scale = 10 ** Math.floor(Math.log10(peak));
  const limit = Math.ceil(peak * 1.12 / scale) * scale;
  line(svg, 35, 205, 345, 205); line(svg, 190, 48, 190, 362);
  label(svg, 349, 200, "+P"); label(svg, 8, 200, "−P");
  label(svg, 196, 44, "+Q"); label(svg, 196, 378, "−Q");
  for (const [x, y, q] of [[270, 125, "Q1"], [105, 125, "Q2"],
    [105, 295, "Q3"], [270, 295, "Q4"]]) label(svg, x, y, q, "plot-quadrant");
  label(svg, 250, 28, `SCALE ±${Math.abs(limit)} W / var`);
  const legend = document.getElementById("pq-legend");
  legend.replaceChildren();
  const placed = [];

  for (const v of vectors) {
    if (v.support === false) {
      const item = document.createElement("span");
      item.className = "pq-warning";
      item.textContent = `${location.toUpperCase()} ${v.phase.toUpperCase()} Q ${signed(v.q.value)} var REPORTED · UNSUPPORTED · NO VECTOR`;
      item.title = `raw words: ${JSON.stringify(v.q.raw_words)}; decoded evidence only`;
      legend.append(item);
      continue;
    }
    const x = 190 + v.p.value / limit * 150, y = 205 - v.q.value / limit * 150;
    line(svg, 190, 205, x, y, "vector");
    svg.lastChild.setAttribute("stroke", COLORS[v.phase]);
    svg.lastChild.setAttribute("stroke-width", "2");
    const length = Math.hypot(x - 190, y - 205);
    if (length > 8) {
      const ux = (x - 190) / length, uy = (y - 205) / length;
      svg.append(shape("polygon", {points:
        `${x},${y} ${x - ux * 10 - uy * 4},${y - uy * 10 + ux * 4} ` +
        `${x - ux * 10 + uy * 4},${y - uy * 10 - ux * 4}`,
        fill: COLORS[v.phase]}));
    }
    svg.append(shape("circle", {cx: x, cy: y, r: 4, fill: COLORS[v.phase]}));
    let lx = Math.max(12, Math.min(350, x + 7)), ly = Math.max(55, Math.min(350, y - 8));
    let attempts = 0;
    while (placed.some(p => Math.abs(p.x - lx) < 34 && Math.abs(p.y - ly) < 15) &&
           attempts++ < 10) {
      ly = Math.min(355, ly + 16);
      if (ly >= 355) { lx = Math.max(12, lx - 38); ly = Math.max(55, y - 8); }
    }
    placed.push({x: lx, y: ly});
    if (Math.hypot(lx - x, ly - y) > 15) line(svg, x, y, lx, ly, "chart-grid");
    svg.append(shape("text", {x: lx, y: ly, fill: COLORS[v.phase],
      "font-size": 12, "font-weight": 800}, v.phase.toUpperCase()));
    const n = location === "inverter" && v.phase !== "total" ?
      snapshot?.derived?.[`inverter_non_active_power_${v.phase}`] : null;
    // Determine Q register ID based on location
    const qId = location === "inverter"
      ? `inverter_reactive_power_${v.phase}`
      : `pcc_reactive_power_${v.phase}`;
    const qSupport = supportFor(qId);
    const item = document.createElement("span");
    item.style.color = COLORS[v.phase];
    item.textContent = `${location.toUpperCase()} ${v.phase.toUpperCase()} P ${signed(v.p.value)} W · ` +
      `Q ${signed(v.q.value)} var REPORTED` +
      (n ? ` · N ${n.value === null ? "WITHHELD" : `${n.value.toFixed(0)} VA`} CALC` : "");
    item.title = `Measured Q register: ${v.q.semantic_status}; sign: ${v.q.sign_status}; ` +
      `raw words: ${JSON.stringify(v.q.raw_words)}; mask: ${maskText(qSupport)}. ` +
      (n ? `${n.assumption}. N is not plotted because it has no verified sign.` : "");
    legend.append(item);
  }

  // Summary note
  const qPeak = Math.max(0, ...drawable.map(v => Math.abs(v.q.value)));
  const note = document.createElement("span");
  note.className = "plot-note";
  note.textContent = location === "pcc" ?
    "PCC VECTORS USE REPORTED Q ONLY · NO CO-LOCATED PCC N IS AVAILABLE" :
    (drawable.length && qPeak < limit * 0.02)
    ? "MEASURED Q IS ZERO/NEGLIGIBLE RELATIVE TO P · VECTOR HEIGHT IS NOT CLIPPED · " +
      "UNSIGNED N IS SHOWN SEPARATELY BELOW, NOT PLOTTED"
    : "VECTORS USE REPORTED Q ONLY · UNSIGNED N IS SHOWN SEPARATELY BELOW";
  legend.append(note);

  // —— Calculations table: one section for inverter, one for PCC ———
  const table = document.getElementById("pq-calculations");
  if (!table) return;
  table.replaceChildren();

  const heading = document.createElement("div");
  heading.className = "pq-calc-head";
  for (const text of ["PHASE", "Q REPORTED", "N CALC (VA)", "PF CALC / PCC REPORTED", "MASK"])
    heading.append(Object.assign(document.createElement("span"), {textContent: text}));
  table.append(heading);

  // Inverter section
  const invTable = document.createElement("div");
  invTable.className = "pq-calc-section";
  const invHeading = document.createElement("div");
  invHeading.className = "pq-calc-subhead";
  invHeading.textContent = "INVERTER AC";
  invTable.append(invHeading);
  for (const phase of ["l1", "l2", "l3"]) {
    renderPhaseCalculations(invTable, phase, map, "inverter", snapshot,
      supportFor,
      p => `inverter_reactive_power_${p}`,
      p => `inverter_non_active_power_${p}`,
      p => `inverter_calculated_pf_${p}`);
  }
  renderTotalCalculations(invTable, map, "inverter", snapshot,
    supportFor,
    p => `inverter_reactive_power_${p}`,
    p => `inverter_non_active_power_${p}`,
    p => `inverter_calculated_pf_${p}`);
  table.append(invTable);

  // PCC section
  const pccTable = document.createElement("div");
  pccTable.className = "pq-calc-section";
  const pccHeading = document.createElement("div");
  pccHeading.className = "pq-calc-subhead";
  pccHeading.textContent = "PCC";
  pccTable.append(pccHeading);
  for (const phase of ["l1", "l2", "l3"]) {
    renderPhaseCalculations(pccTable, phase, map, "pcc", snapshot,
      supportFor,
      p => `pcc_reactive_power_${p}`,
      p => `pcc_non_active_power_${p}`,
      p => `pcc_calculated_pf_${p}`);
  }
  // Note: PCC total apparent power uses the reported register
  const pccTotalS = map.get("pcc_apparent_power_total_reported");
  const pccTotalQ = map.get("pcc_reactive_power_total");
  const pccTotalRow = document.createElement("div");
  pccTotalRow.className = "pq-calc-row pq-total";
  pccTotalRow.append(
    Object.assign(document.createElement("span"), {textContent: "TOTAL"}),
    Object.assign(document.createElement("span"), {
      textContent: pccTotalQ ? `${signed(pccTotalQ.value)} var${supportFor("pcc_reactive_power_total") === false ? " (UNSUPPORTED)" : ""}` : "—"}),
    Object.assign(document.createElement("span"), {
      textContent: pccTotalS ? `S ${signed(pccTotalS.value)} VA` : "N unavailable"}),
    Object.assign(document.createElement("span"), {
      textContent: "—"}),
    Object.assign(document.createElement("span"), {
      textContent: maskText(supportFor("pcc_reactive_power_total")),
      className: supportFor("pcc_reactive_power_total") === false ? "pq-warning" : ""}));
  pccTable.append(pccTotalRow);
  table.append(pccTable);
}
