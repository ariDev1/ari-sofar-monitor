// Plot geometry is display-only. Signed Q comes exclusively from the reported
// register; unsigned inverter N cannot establish an angle or a quadrant.
import {byName, signed} from "./measurements.js";
import {COLORS} from "./history-config.js";

const SVG = "http://www.w3.org/2000/svg";
const shape = (tag, attrs, text) => {
  const el = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  if (text !== undefined) el.textContent = text;
  return el;
};
const supportLabel = value => value === true ? "supported" :
  value === false ? "unsupported" : "unknown";

export function renderQuadrant(snapshot) {
  const svg = document.getElementById("pq-plot");
  svg.replaceChildren();
  const location = document.getElementById("pq-location").value;
  const phase = ["l1", "l2", "l3", "total"].find(p =>
    document.getElementById(`show-${p}`).checked) || "total";
  const map = byName(snapshot);
  const cap = snapshot?.ac_capability;
  const capability = id => cap?.available ?
    cap.registers?.find(r => r.measurement_id === id)?.supported ?? null : null;
  const p = map.get(`${location}_active_power_${phase}`);
  const q = map.get(`${location}_reactive_power_${phase}`);
  const qStatus = capability(`${location}_reactive_power_${phase}`);
  const validQ = Boolean(q && qStatus === true);
  const n = location === "inverter" && phase !== "total" ?
    snapshot?.derived?.[`inverter_non_active_power_${phase}`] : null;
  const sReported = phase === "total" ? map.get(`${location}_apparent_power_total_reported`) : null;
  const s = sReported && capability(sReported.name) === false ? null : phase === "total" ? sReported :
    location === "inverter" ? snapshot?.derived?.[`inverter_apparent_power_${phase}`] : null;
  const pf = location === "pcc" && phase !== "total" ?
    map.get(`pcc_power_factor_${phase}`) : location === "inverter" ?
      phase === "total" ? map.get("power_factor_total_reported") :
        snapshot?.derived?.[`inverter_calculated_pf_${phase}`] : null;

  const validPf = pf && (!pf.name || capability(pf.name) !== false) ? pf : null;
  const requested = Number(document.getElementById("pq-scale").value);
  const peak = Math.max(1, Math.abs(p?.value || 0), validQ ? Math.abs(q.value) : 0);
  const decade = 10 ** Math.floor(Math.log10(peak));
  const automatic = Math.ceil(peak * 1.12 / decade) * decade;
  const limit = requested > 0 && Number.isFinite(requested) ? requested : automatic;
  const cx = 215, cy = 197, radius = 158;
  const line = (x1, y1, x2, y2, klass) =>
    svg.append(shape("line", {x1, y1, x2, y2, class: klass}));
  const text = (x, y, value, klass = "plot-label") =>
    svg.append(shape("text", {x, y, class: klass}, value));
  line(cx - radius, cy, cx + radius, cy, "plot-axis");
  line(cx, cy - radius, cx, cy + radius, "plot-axis");
  text(383, cy + 5, "+P"); text(24, cy + 5, "−P");
  text(cx + 7, 28, "+Q"); text(cx + 7, 374, "−Q");
  for (const [x, y, label] of [[311, 100, "Q1"], [97, 100, "Q2"],
    [97, 304, "Q3"], [311, 304, "Q4"]]) text(x, y, label, "plot-quadrant");
  text(248, 23, `SCALE ±${limit} W / var`);

  const legend = document.getElementById("pq-legend");
  legend.replaceChildren();
  const notice = document.createElement("span");
  notice.className = "plot-note";
  if (!p) notice.textContent = "Active-power measurement unavailable — see measurement evidence.";
  else if (!validQ) notice.textContent =
    "Signed reactive power unavailable — see measurement evidence. P axis only; no physical quadrant.";
  else notice.textContent = `${location.toUpperCase()} ${phase.toUpperCase()} · REPORTED P / Q`;
  notice.title = q ? `raw words: ${JSON.stringify(q.raw_words)}; Q capability: ${supportLabel(qStatus)}` :
    "No reported Q in this completed cycle";
  legend.append(notice);

  if (p) {
    // Clip only plot geometry to the axes; the readout retains the original values.
    const x = cx + Math.max(-1, Math.min(1, p.value / limit)) * radius;
    const y = validQ ? cy - Math.max(-1, Math.min(1, q.value / limit)) * radius : cy;
    line(cx, cy, x, y, validQ ? "vector" : "active-only");
    svg.lastChild.setAttribute("stroke", COLORS[phase]);
    svg.append(shape("circle", {cx: x, cy: y, r: 5, fill: COLORS[phase]}));
    if (!validQ) text(Math.max(55, Math.min(338, x + 8)), cy - 9, "P ONLY", "plot-label");
    if (Math.abs(p.value) > limit || validQ && Math.abs(q.value) > limit)
      text(40, 35, "OUTSIDE DISPLAY SCALE · VALUES UNCHANGED", "plot-label");
  }

  const info = document.getElementById("pq-calculations");
  info.replaceChildren();
  const readout = (label, value, evidence) => {
    const row = document.createElement("span");
    row.title = evidence || "";
    const title = document.createElement("b");
    title.textContent = label;
    const number = document.createElement("strong");
    number.textContent = value;
    row.append(title, number);
    info.append(row);
  };
  readout("LOCATION", location === "pcc" ? "PCC" : "INVERTER AC");
  readout("PHASE", phase.toUpperCase());
  readout("P · REPORTED", p ? `${signed(p.value)} W` : "—");
  readout("Q · REPORTED", validQ ? `${signed(q.value)} var` : "—",
    q ? `capability ${supportLabel(qStatus)}; original words ${JSON.stringify(q.raw_words)}` : "not acquired");
  readout(s?.sources ? "S · CALCULATED" : "S · REPORTED", s ? `${s.value.toFixed(1)} VA` : "—");
  readout("N · CALCULATED", n?.value != null ? `${n.value.toFixed(1)} VA` : "—",
    n?.assumption || "No co-located inverter calculation");
  readout(pf?.sources ? "PF · CALCULATED" : "PF · REPORTED",
    validPf ? validPf.value.toFixed(3) : "—");
  readout("P/Q ANGLE · CALC", p && validQ ?
    `${(Math.atan2(q.value, p.value) * 180 / Math.PI).toFixed(1)}°` : "—",
    "Calculated atan2(reported Q, reported P); not a measured voltage-current phase angle");
  readout("QUADRANT", p && validQ && p.value !== 0 && q.value !== 0 ?
    `Q${p.value > 0 ? q.value > 0 ? 1 : 4 : q.value > 0 ? 2 : 3}` : "—");

  const diagnostics = document.getElementById("pq-diagnostics");
  diagnostics.replaceChildren();
  diagnostics.textContent = `Q register: ${q ? `0x${q.raw_address.toString(16).toUpperCase()}` : "not acquired"} · ` +
    `capability: ${supportLabel(qStatus)} · raw words: ${q ? JSON.stringify(q.raw_words) : "none"} · ` +
    `decoder: ${q?.decoder_version || "none"} · catalogue: ${q ? `${q.catalogue_id}@${q.catalogue_version}` : "none"} · ` +
    `semantics: ${q?.semantic_status || "unavailable"} · ` +
    `P/Q/S comparison: ${location === "inverter" && phase === "total" ?
      JSON.stringify(snapshot?.derived?.inverter_total_power_triangle || "unavailable") : "not applicable"}`;
}
