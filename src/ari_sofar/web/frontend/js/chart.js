// Shared live/history time-series chart renderer.
//
// Drawing follows the proven measurement history plot: stored samples are
// connected with a gap-aware step/hold trace (trend.js), axes use readable
// "nice" ticks, active power is zero-centred with an explicit zero reference,
// and verified control events are drawn as labelled vertical markers. Series
// paths are always unfilled lines; no filled polygons are created here.
import {stepPath} from "./trend.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function svgNode(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    node.setAttribute(key, String(value));
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

export function niceTickValues(minimum, maximum, target = 4) {
  const span = maximum - minimum;
  if (!(span > 0) || !Number.isFinite(span)) return [minimum, maximum];
  const rough = span / Math.max(1, target - 1);
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 2.5, 5, 10]
    .find(multiple => multiple * magnitude >= rough) || 10) * magnitude;
  const values = [];
  const start = Math.ceil(minimum / step - 1e-9) * step;
  for (let value = start;
       value <= maximum + step * 1e-9 && values.length < 40;
       value += step) {
    const rounded = Number(value.toPrecision(12));
    if (rounded >= minimum - 1e-9 && rounded <= maximum + 1e-9) values.push(rounded);
  }
  if (values.length < 2) return [minimum, maximum];
  return [...new Set(values)];
}

function finiteNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function tickText(value, unit) {
  const absolute = Math.abs(value);
  const digits = absolute >= 100 ? 0 : absolute >= 10 ? 1 : absolute > 0 ? 2 : 0;
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

function utcClock(value) {
  return new Date(value).toISOString().slice(11, 19);
}

function chartDimensions(svg) {
  const fallbackWidth = Number(svg.dataset.fallbackWidth) || 420;
  const fallbackHeight = Number(svg.dataset.fallbackHeight) || 170;
  const width = Math.max(220, Math.round(svg.clientWidth || fallbackWidth));
  const height = Math.max(120, Math.round(svg.clientHeight || fallbackHeight));
  return {width, height};
}

export function renderTimeSeriesChart(svg, {
  series = [],
  events = [],
  unit = "W",
  gapSeconds = 6,
  emptyMessage = "Waiting for live electrical samples…",
} = {}) {
  if (!svg) return;
  svg.replaceChildren();
  const {width, height} = chartDimensions(svg);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const left = width < 320 ? 46 : 58;
  const right = 12;
  const top = 22;
  const bottom = 26;
  const plotWidth = Math.max(60, width - left - right);
  const plotHeight = Math.max(60, height - top - bottom);
  const plotRight = left + plotWidth;
  const plotBottom = top + plotHeight;

  const prepared = series.map(item => ({
    ...item,
    points: (item.points || [])
      .map(point => ({time: finiteNumber(point.time), value: finiteNumber(point.value)}))
      .filter(point => point.time !== null && point.value !== null)
      .sort((a, b) => a.time - b.time),
  }));
  const samples = prepared.flatMap(item => item.points);
  if (!samples.length) {
    svg.append(svgNode("text", {
      x: width / 2, y: height / 2, "text-anchor": "middle",
      class: "control-chart-empty",
    }, emptyMessage));
    return;
  }

  const allEvents = (events || [])
    .map((event, index) => ({
      ...event, at: finiteNumber(event.at), index,
    }))
    .filter(event => event.at !== null);
  let xMin = Math.min(...samples.map(point => point.time));
  let xMaxRaw = Math.max(...samples.map(point => point.time));
  // Include nearby verified change markers in the visible time domain so a
  // marker that arrives between live samples is not hidden until the next one.
  for (const event of allEvents) {
    if (event.at >= xMin - 120000 && event.at <= xMaxRaw + 120000) {
      xMin = Math.min(xMin, event.at);
      xMaxRaw = Math.max(xMaxRaw, event.at);
    }
  }
  const xMax = xMaxRaw > xMin ? xMaxRaw : xMin + 1000;
  // Active power is signed: keep zero centred in the visible range so the
  // zero reference is always explicitly visible, including while values are
  // small or all on one side of zero.
  const maxAbs = Math.max(0, ...samples.map(point => Math.abs(point.value)));
  const limit = maxAbs > 0 ? maxAbs * 1.1 : 1;
  const yMin = -limit;
  const yMax = limit;
  const x = time => left + ((time - xMin) / Math.max(1, xMax - xMin)) * plotWidth;
  const y = value => top + (1 - (value - yMin) / (yMax - yMin)) * plotHeight;
  const clamp = value => Math.max(top, Math.min(plotBottom - 1, value));

  const xTickCount = width < 320 ? 3 : 4;
  for (let index = 0; index < xTickCount; index++) {
    const fraction = index / Math.max(1, xTickCount - 1);
    const xPos = left + fraction * plotWidth;
    if (index > 0 && index < xTickCount - 1) {
      svg.append(svgNode("line", {
        x1: xPos, y1: top, x2: xPos, y2: plotBottom,
        class: "control-chart-grid",
      }));
    }
    const at = xMin + fraction * (xMax - xMin);
    const anchor = index === 0 ? "start" : index === xTickCount - 1 ? "end" : "middle";
    svg.append(svgNode("text", {
      x: xPos, y: height - 7, "text-anchor": anchor,
      class: "control-chart-label",
    }, utcClock(at)));
  }

  const ticks = niceTickValues(yMin, yMax, plotHeight < 140 ? 3 : 4);
  if (!ticks.some(value => Math.abs(value) < 1e-9)) ticks.push(0);
  ticks.sort((a, b) => a - b);
  for (const value of ticks) {
    const yPos = y(value);
    if (yPos < top - 0.5 || yPos > plotBottom + 0.5) continue;
    svg.append(svgNode("line", {
      x1: left, y1: yPos, x2: plotRight, y2: yPos,
      class: Math.abs(value) < 1e-9 ? "control-chart-zero" : "control-chart-grid",
    }));
    svg.append(svgNode("text", {
      x: left - 6, y: yPos + 3.5, "text-anchor": "end",
      class: "control-chart-label",
    }, tickText(value, unit)));
  }
  // Explicit zero reference even when the tick list is sparse.
  if (yMin <= 0 && yMax >= 0) {
    const zeroY = clamp(y(0));
    if (!svg.querySelector(".control-chart-zero")) {
      svg.append(svgNode("line", {
        x1: left, y1: zeroY, x2: plotRight, y2: zeroY,
        class: "control-chart-zero",
      }));
    }
  }
  svg.append(svgNode("line", {
    x1: left, y1: top, x2: left, y2: plotBottom,
    class: "control-chart-axis",
  }));
  svg.append(svgNode("line", {
    x1: left, y1: plotBottom, x2: plotRight, y2: plotBottom,
    class: "control-chart-axis",
  }));
  svg.append(svgNode("text", {
    x: 4, y: top - 7, class: "control-chart-axis-label",
  }, unit || ""));
  svg.append(svgNode("text", {
    x: plotRight, y: top - 7, "text-anchor": "end",
    class: "control-chart-axis-label",
  }, "UTC"));

  for (const item of prepared) {
    if (!item.points.length) continue;
    const geometry = stepPath(item.points, {
      x, y, gapSeconds, clamp,
    });
    if (geometry.d) {
      svg.append(svgNode("path", {
        d: geometry.d,
        fill: "none",
        class: `control-chart-series control-series-${item.cls}`,
        "data-series": item.key,
        "data-segments": geometry.segments,
        "aria-label": `${item.label || item.key} gap-aware step trace of live samples`,
      }));
    }
    if (item.points.length === 1) {
      const point = item.points[0];
      svg.append(svgNode("circle", {
        cx: x(point.time).toFixed(1), cy: clamp(y(point.value)).toFixed(1), r: 3,
        class: `control-chart-point control-series-${item.cls}`,
        "data-series": item.key,
      }));
    }
  }

  const visibleEvents = allEvents.filter(event =>
    event.at >= xMin && event.at <= xMax);
  visibleEvents.forEach((event, index) => {
    const eventX = x(event.at);
    const marker = svgNode("line", {
      x1: eventX, x2: eventX, y1: top, y2: plotBottom,
      class: "control-chart-event history-command-event",
      "data-event-type": event.eventType || "control_event",
      "data-event-id": event.eventId || "",
      "data-parameter-change": event.parameterChange ? "true" : "false",
    });
    marker.append(svgNode("title", {}, [
      event.label || event.eventType || "verified parameter change",
      event.summary || "",
      event.at ? new Date(event.at).toISOString() : "",
    ].filter(Boolean).join(" · ")));
    svg.append(marker);
    const labelX = Math.min(plotRight - 2, Math.max(left + 2, eventX + 3));
    const anchor = eventX > left + plotWidth * 0.72 ? "end" : "start";
    svg.append(svgNode("text", {
      x: anchor === "end" ? Math.max(left + 2, eventX - 3) : labelX,
      y: top + 10 + (index % 2) * 11,
      "text-anchor": anchor,
      class: "control-chart-event-label",
      "data-event-id": event.eventId || "",
    }, (event.label || event.eventType || "change").slice(0, 26)));
  });
}
