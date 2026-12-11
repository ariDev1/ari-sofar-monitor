import {byName, signed} from "./measurements.js";
const SVG = "http://www.w3.org/2000/svg";
const colors = {l1: "#70d7ff", l2: "#76e2a0", l3: "#ffd166", total: "#ff8bd1"};
const shape = (tag, attributes, label) => {
  const el = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  if (label !== undefined) el.textContent = label;
  return el;
};
function line(svg, x1, y1, x2, y2, className = "plot-axis") {
  svg.append(shape("line", {x1, y1, x2, y2, class: className}));
}
function label(svg, x, y, value, className = "plot-label") {
  svg.append(shape("text", {x, y, class: className}, value));
}
export function renderQuadrant(snapshot) {
  const svg = document.getElementById("pq-plot");
  svg.replaceChildren();
  const map = byName(snapshot), location = document.getElementById("pq-location").value;
  const vectors = ["l1", "l2", "l3", "total"].map(phase => ({
    phase, p: map.get(`${location}_active_power_${phase}`),
    q: map.get(`${location}_reactive_power_${phase}`),
  })).filter(v => v.p && v.q && document.getElementById(`show-${v.phase}`).checked);
  // Scale geometry, not evidence. One common scale across all visible vectors.
  const peak = Math.max(1, ...vectors.flatMap(v => [Math.abs(v.p.value), Math.abs(v.q.value)]));
  const scale = 10 ** Math.floor(Math.log10(peak));
  const limit = Math.ceil(peak * 1.12 / scale) * scale;
  line(svg, 35, 205, 345, 205); line(svg, 190, 48, 190, 362);
  label(svg, 349, 200, "+P"); label(svg, 8, 200, "−P");
  label(svg, 196, 44, "+Q"); label(svg, 196, 378, "−Q");
  for (const [x, y, q] of [[270, 125, "Q1"], [105, 125, "Q2"],
    [105, 295, "Q3"], [270, 295, "Q4"]]) label(svg, x, y, q, "plot-quadrant");
  label(svg, 290, 28, `SCALE ±${signed(limit)} W / var`);
  const legend = document.getElementById("pq-legend");
  legend.replaceChildren();
  for (const v of vectors) {
    const x = 190 + v.p.value / limit * 150, y = 205 - v.q.value / limit * 150;
    line(svg, 190, 205, x, y, "vector");
    svg.lastChild.setAttribute("stroke", colors[v.phase]);
    svg.lastChild.setAttribute("stroke-width", "2");
    svg.append(shape("circle", {cx: x, cy: y, r: 4, fill: colors[v.phase]}));
    label(svg, x + 5, y - 5, v.phase.toUpperCase(), "plot-legend");
    const item = document.createElement("span");
    item.style.color = colors[v.phase];
    item.textContent = `${v.phase.toUpperCase()} P ${signed(v.p.value)} W · Q ${signed(v.q.value)} var`;
    item.title = `Reactive register: ${v.q.semantic_status}; sign: ${v.q.sign_status}`;
    legend.append(item);
  }
}
