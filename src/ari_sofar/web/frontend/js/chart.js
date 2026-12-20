// Shared live/history time-series chart renderer.
//
// Drawing follows the proven measurement history plot: stored samples are
// connected with a gap-aware step/hold trace (trend.js), axes use readable
// "nice" ticks, signed power channels are zero-centred with an explicit zero
// reference, and verified control events are drawn as vertical markers. Series
// paths are always unfilled lines; no filled polygons are created here.
//
// Live polls update the existing SVG nodes, path data and text in place. Axes,
// labels, traces and markers are only rebuilt when their structure (dimensions,
// tick count, series set or event identity set) actually changes.
import {monotonePath, rollingTrend, stepPath} from "./trend.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const chartState = new WeakMap();

function svgNode(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    node.setAttribute(key, String(value));
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function setAttrs(node, attrs) {
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    const text = String(value);
    if (node.getAttribute(key) !== text) node.setAttribute(key, text);
  }
}

function setText(node, text) {
  const value = text === null || text === undefined ? "" : String(text);
  if (node.textContent !== value) node.textContent = value;
}

function ensureCount(list, count, create, parent) {
  while (list.length < count) {
    const node = create();
    parent.append(node);
    list.push(node);
  }
  while (list.length > count) list.pop().remove();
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

function emptyCache(svg, width, height, emptyMessage) {
  svg.replaceChildren();
  const text = svgNode("text", {
    x: width / 2, y: height / 2, "text-anchor": "middle",
    class: "control-chart-empty",
  }, emptyMessage);
  svg.append(text);
  const state = {empty: true, width, height};
  chartState.set(svg, state);
  return state;
}

function buildCache(svg, width, height, xTickCount, optionsKey) {
  svg.replaceChildren();
  const sampleLayer = svgNode("g", {class: "control-chart-samples"});
  const state = {
    empty: false,
    width,
    height,
    xTickCount,
    optionsKey,
    xGrid: [],
    xLabels: [],
    yGrid: [],
    yLabels: [],
    zeroLine: svgNode("line", {class: "control-chart-zero"}),
    axisLeft: svgNode("line", {class: "control-chart-axis"}),
    axisBottom: svgNode("line", {class: "control-chart-axis"}),
    unitLabel: svgNode("text", {class: "control-chart-axis-label"}),
    utcLabel: svgNode("text", {
      class: "control-chart-axis-label", "text-anchor": "end",
    }, "UTC"),
    series: new Map(),
    sampleLayer,
    events: [],
    eventSignature: null,
  };
  svg.append(state.zeroLine, state.axisLeft, state.axisBottom,
    state.unitLabel, state.utcLabel, sampleLayer);
  chartState.set(svg, state);
  return state;
}

function ensureSeries(state, svg, item) {
  let entry = state.series.get(item.key);
  if (entry) return entry;
  const trendPath = svgNode("path", {
    fill: "none",
    class: `control-chart-trend control-series-${item.cls}`,
    "data-series": item.key,
    "aria-label": `${item.label || item.key} derived trend`,
  });
  const path = svgNode("path", {
    fill: "none",
    class: `control-chart-series control-series-${item.cls}`,
    "data-series": item.key,
    "aria-label": `${item.label || item.key} gap-aware step trace of stored samples`,
  });
  const circle = svgNode("circle", {
    r: 0, class: `control-chart-point control-series-${item.cls}`,
    "data-series": item.key,
  });
  svg.insertBefore(trendPath, state.sampleLayer);
  svg.insertBefore(path, state.sampleLayer);
  svg.insertBefore(circle, state.sampleLayer);
  entry = {path, circle, trendPath};
  state.series.set(item.key, entry);
  return entry;
}

function renderEvents(svg, state, visibleEvents, geometry, eventLabels) {
  const {left, top, plotBottom, plotRight, plotWidth, x} = geometry;
  const signature = visibleEvents.map(event =>
    `${event.eventId || event.index}:${event.at}:${event.state || ""}:${event.label || ""}:${event.summary || ""}`).join("|")
    + `|labels:${eventLabels ? "1" : "0"}`;
  if (signature !== state.eventSignature) {
    for (const entry of state.events) {
      entry.marker.remove();
      entry.label?.remove();
    }
    state.events = visibleEvents.map((event, index) => {
      const marker = svgNode("line", {
        class: "control-chart-event history-command-event" +
          (event.state ? ` control-event-${event.state}` : ""),
        "data-event-type": event.eventType || "control_event",
        "data-event-id": event.eventId || "",
        "data-command-state": event.state || "",
        "data-parameter-change": event.parameterChange ? "true" : "false",
      });
      marker.append(svgNode("title", {}, [
        event.label || event.eventType || "verified parameter change",
        event.summary || "",
        event.at ? new Date(event.at).toISOString() : "",
      ].filter(Boolean).join(" · ")));
      let label = null;
      if (eventLabels) {
        label = svgNode("text", {
          class: "control-chart-event-label" +
            (event.state ? ` control-event-label-${event.state}` : ""),
          "data-event-id": event.eventId || "",
        }, (event.label || event.eventType || "change").slice(0, 32));
        svg.append(label);
      }
      svg.append(marker);
      return {marker, label, event, index};
    });
    state.eventSignature = signature;
  }
  state.events.forEach((entry, index) => {
    const event = visibleEvents[index] || entry.event;
    const eventX = x(event.at);
    setAttrs(entry.marker, {
      x1: eventX, x2: eventX, y1: top, y2: plotBottom,
    });
    if (entry.label) {
      const anchor = eventX > left + plotWidth * 0.72 ? "end" : "start";
      const labelX = anchor === "end"
        ? Math.max(left + 2, eventX - 3)
        : Math.min(plotRight - 2, Math.max(left + 2, eventX + 3));
      setAttrs(entry.label, {
        x: labelX, y: top + 10 + (index % 2) * 11, "text-anchor": anchor,
      });
      setText(entry.label, (event.label || event.eventType || "change").slice(0, 32));
    }
    const title = entry.marker.querySelector("title");
    if (title) setText(title, [
      event.label || event.eventType || "verified parameter change",
      event.summary || "",
      event.at ? new Date(event.at).toISOString() : "",
    ].filter(Boolean).join(" · "));
  });
}

export function renderTimeSeriesChart(svg, {
  series = [],
  events = [],
  unit = "W",
  gapSeconds = 6,
  emptyMessage = "Waiting for live electrical samples…",
  startTime = null,
  endTime = null,
  signed = true,
  yMin = null,
  yMax = null,
  interactive = false,
  showSamples = true,
  showTrace = true,
  selectedPointKey = null,
  onPointClick = null,
  trend = null,
  eventLabels = true,
} = {}) {
  if (!svg) return;
  const {width, height} = chartDimensions(svg);
  const prepared = series.map(item => ({
    ...item,
    points: (item.points || [])
      .map(point => ({
        time: finiteNumber(point.time),
        value: finiteNumber(point.value),
        pointKey: point.key ?? null,
        sample: point.sample ?? null,
        indicator: point.indicator ?? null,
      }))
      .filter(point => point.time !== null && point.value !== null)
      .sort((a, b) => a.time - b.time),
  }));
  const samples = prepared.flatMap(item => item.points);
  if (!samples.length) {
    const current = chartState.get(svg);
    if (!current || !current.empty || current.width !== width || current.height !== height) {
      emptyCache(svg, width, height, emptyMessage);
    }
    return;
  }

  const left = width < 320 ? 46 : 58;
  const right = 12;
  const top = 22;
  const bottom = 26;
  const plotWidth = Math.max(60, width - left - right);
  const plotHeight = Math.max(60, height - top - bottom);
  const plotRight = left + plotWidth;
  const plotBottom = top + plotHeight;
  const xTickCount = width < 320 ? 3 : 4;
  const trendEnabled = Boolean(trend?.enabled);
  const optionsKey = [
    interactive ? "i" : "-", eventLabels ? "l" : "-",
    trendEnabled ? `t:${trend.windowSeconds}:${trend.method}` : "-",
  ].join("|");

  let state = chartState.get(svg);
  if (!state || state.empty || state.width !== width || state.height !== height ||
      state.xTickCount !== xTickCount || state.optionsKey !== optionsKey) {
    state = buildCache(svg, width, height, xTickCount, optionsKey);
  }
  if (svg.getAttribute("viewBox") !== `0 0 ${width} ${height}`) {
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  }

  const allEvents = (events || [])
    .map((event, index) => ({
      ...event, at: finiteNumber(event.at), index,
    }))
    .filter(event => event.at !== null);
  const fixedStart = finiteNumber(startTime);
  const fixedEnd = finiteNumber(endTime);
  let xMin, xMaxRaw;
  if (fixedStart !== null && fixedEnd !== null && fixedEnd > fixedStart) {
    xMin = fixedStart;
    xMaxRaw = fixedEnd;
  } else {
    xMin = Math.min(...samples.map(point => point.time));
    xMaxRaw = Math.max(...samples.map(point => point.time));
    // Include nearby verified change markers in the visible time domain so a
    // marker that arrives between live samples is not hidden until the next one.
    for (const event of allEvents) {
      if (event.at >= xMin - 120000 && event.at <= xMaxRaw + 120000) {
        xMin = Math.min(xMin, event.at);
        xMaxRaw = Math.max(xMaxRaw, event.at);
      }
    }
  }
  const xMax = xMaxRaw > xMin ? xMaxRaw : xMin + 1000;
  let minimum, maximum;
  const explicitMin = finiteNumber(yMin);
  const explicitMax = finiteNumber(yMax);
  if (explicitMin !== null && explicitMax !== null && explicitMin >= explicitMax) {
    emptyCache(svg, width, height, "Invalid Y-axis range · minimum must be less than maximum");
    return;
  }
  if (signed) {
    const maxAbs = Math.max(0, ...samples.map(point => Math.abs(point.value)));
    const limit = maxAbs > 0 ? maxAbs * 1.1 : 1;
    minimum = -limit;
    maximum = limit;
  } else {
    minimum = Math.min(...samples.map(point => point.value));
    maximum = Math.max(...samples.map(point => point.value));
    if (!(maximum > minimum)) {
      const padding = Math.max(1, Math.abs(minimum) * 0.1);
      minimum -= padding;
      maximum += padding;
    } else {
      const padding = Math.max(0.01, (maximum - minimum) * 0.1,
        Math.abs(minimum) * 0.005);
      minimum -= padding;
      maximum += padding;
    }
  }
  if (explicitMin !== null) minimum = explicitMin;
  if (explicitMax !== null) maximum = explicitMax;
  if (!(maximum > minimum)) {
    emptyCache(svg, width, height, "Invalid Y-axis range · minimum must be less than maximum");
    return;
  }
  const x = time => left + ((time - xMin) / Math.max(1, xMax - xMin)) * plotWidth;
  const y = value => top + (1 - (value - minimum) / (maximum - minimum)) * plotHeight;
  const clamp = value => Math.max(top, Math.min(plotBottom - 1, value));

  ensureCount(state.xGrid, Math.max(0, xTickCount - 2), () =>
    svgNode("line", {class: "control-chart-grid"}), svg);
  state.xGrid.forEach((line, index) => {
    const fraction = (index + 1) / Math.max(1, xTickCount - 1);
    const xPos = left + fraction * plotWidth;
    setAttrs(line, {x1: xPos, y1: top, x2: xPos, y2: plotBottom});
  });
  ensureCount(state.xLabels, xTickCount, () =>
    svgNode("text", {class: "control-chart-label"}), svg);
  state.xLabels.forEach((label, index) => {
    const fraction = index / Math.max(1, xTickCount - 1);
    const xPos = left + fraction * plotWidth;
    const at = xMin + fraction * (xMax - xMin);
    const anchor = index === 0 ? "start" : index === xTickCount - 1 ? "end" : "middle";
    setAttrs(label, {x: xPos, y: height - 7, "text-anchor": anchor});
    setText(label, utcClock(at));
  });

  const ticks = niceTickValues(minimum, maximum, plotHeight < 140 ? 3 : 4);
  if (!ticks.some(value => Math.abs(value) < 1e-9)) ticks.push(0);
  ticks.sort((a, b) => a - b);
  const visibleTicks = ticks.filter(value => {
    const yPos = y(value);
    return yPos >= top - 0.5 && yPos <= plotBottom + 0.5;
  });
  const nonZeroTicks = visibleTicks.filter(value => Math.abs(value) >= 1e-9);
  ensureCount(state.yGrid, nonZeroTicks.length, () =>
    svgNode("line", {class: "control-chart-grid"}), svg);
  state.yGrid.forEach((line, index) => {
    const yPos = y(nonZeroTicks[index]);
    setAttrs(line, {x1: left, y1: yPos, x2: plotRight, y2: yPos});
  });
  ensureCount(state.yLabels, visibleTicks.length, () =>
    svgNode("text", {class: "control-chart-label", "text-anchor": "end"}), svg);
  state.yLabels.forEach((label, index) => {
    const value = visibleTicks[index];
    setAttrs(label, {x: left - 6, y: y(value) + 3.5});
    setText(label, tickText(value, unit));
  });
  // Explicit zero reference always rendered, including sparse tick lists.
  const zeroY = clamp(y(0));
  setAttrs(state.zeroLine, {
    x1: left, y1: zeroY, x2: plotRight, y2: zeroY,
  });
  if (state.zeroLine.parentNode !== svg) svg.append(state.zeroLine);
  if (state.axisLeft.parentNode !== svg) svg.append(state.axisLeft);
  if (state.axisBottom.parentNode !== svg) svg.append(state.axisBottom);
  if (state.unitLabel.parentNode !== svg) svg.append(state.unitLabel);
  if (state.utcLabel.parentNode !== svg) svg.append(state.utcLabel);
  if (state.sampleLayer.parentNode !== svg) svg.append(state.sampleLayer);
  setAttrs(state.axisLeft, {x1: left, y1: top, x2: left, y2: plotBottom});
  setAttrs(state.axisBottom, {x1: left, y1: plotBottom, x2: plotRight, y2: plotBottom});
  setAttrs(state.unitLabel, {x: 4, y: top - 7});
  setText(state.unitLabel, unit || "");
  setAttrs(state.utcLabel, {x: plotRight, y: top - 7});

  const activeKeys = new Set();
  const pointNodes = [];
  for (const item of prepared) {
    activeKeys.add(item.key);
    const entry = ensureSeries(state, svg, item);
    const stroke = item.color || "var(--accent)";
    const dash = item.dash || null;
    setAttrs(entry.path, {
      class: `control-chart-series control-series-${item.cls}` +
        (item.estimated ? " is-estimated" : ""),
      "data-series": item.key,
      fill: "none",
      stroke,
      "stroke-width": item.strokeWidth || 1.6,
      "stroke-dasharray": dash || "none",
    });
    setAttrs(entry.trendPath, {
      class: `control-chart-trend control-series-${item.cls}`,
      "data-series": item.key,
      fill: "none",
      stroke,
      "stroke-width": 1.2,
      opacity: 0.65,
      "stroke-dasharray": item.trendDash || "4 3",
    });
    if (!item.points.length) {
      setAttrs(entry.path, {d: "", "data-segments": 0});
      setAttrs(entry.circle, {r: 0});
      setAttrs(entry.trendPath, {d: "", "data-segments": 0});
      continue;
    }
    if (showTrace) {
      const geometry = stepPath(item.points, {x, y, gapSeconds, clamp});
      setAttrs(entry.path, {
        d: geometry.d || "",
        fill: "none",
        "data-segments": geometry.segments || 0,
      });
    } else {
      setAttrs(entry.path, {d: "", fill: "none", "data-segments": 0});
    }
    if (trendEnabled) {
      const trendPoints = rollingTrend(item.points, {
        windowSeconds: trend.windowSeconds || 15,
        method: trend.method || "mean",
        gapSeconds,
        minSamples: 3,
      });
      const trendGeometry = trendPoints.length > 1 ?
        monotonePath(trendPoints, {x, y, gapSeconds, clamp}) : null;
      setAttrs(entry.trendPath, {
        d: trendGeometry?.d || "",
        "data-segments": trendGeometry?.segments || 0,
      });
    } else {
      setAttrs(entry.trendPath, {d: ""});
    }
    if (showSamples && item.points.length === 1) {
      const point = item.points[0];
      setAttrs(entry.circle, {
        cx: x(point.time).toFixed(1),
        cy: clamp(y(point.value)).toFixed(1),
        r: 3,
        fill: stroke,
      });
    } else {
      setAttrs(entry.circle, {r: 0});
    }
    if (interactive && showSamples) {
      for (const point of item.points) {
        const px = x(point.time), actualY = y(point.value), py = clamp(actualY);
        const pointKey = `${item.key}|${point.pointKey ?? `${point.time}:${point.value}`}`;
        const sampleInfo = point.indicator || point.sample?.indicator || {};
        const selected = selectedPointKey && selectedPointKey === pointKey;
        const marker = item.marker || "circle";
        const radius = marker === "ring" ? (selected ? 4.2 : 2.8) :
          (selected ? 3.6 : 2.1);
        const common = {
          class: "control-chart-sample" + (selected ? " is-selected" : ""),
          opacity: selected ? 1 : 0.78,
          fill: marker === "ring" ? "var(--inset)" : stroke,
          stroke: marker === "ring" ? (selected ? "var(--text)" : stroke) :
            (selected ? "var(--text)" : "none"),
          "stroke-width": marker === "ring" || selected ? 1.3 : 0,
          "data-series": item.key,
          "data-point-key": pointKey,
          "data-marker": marker,
          "data-measurement-id": point.sample?.measurement_id ?? null,
          "data-evidence-id": point.sample?.evidence_id ?? null,
          "data-indicator": sampleInfo.symbols || "",
          "data-capability": point.sample?.capability_status || "",
          "data-outside-range": actualY !== py ? "true" : "false",
        };
        let sampleNode;
        if (marker === "square" || marker === "diamond") {
          const size = (selected ? 6.2 : 4.2);
          const rectAttrs = {
            ...common,
            x: (px - size / 2).toFixed(2),
            y: (py - size / 2).toFixed(2),
            width: size.toFixed(2),
            height: size.toFixed(2),
          };
          if (marker === "diamond")
            rectAttrs.transform = `rotate(45 ${px.toFixed(2)} ${py.toFixed(2)})`;
          sampleNode = svgNode("rect", rectAttrs);
        } else {
          sampleNode = svgNode("circle", {
            ...common,
            cx: px.toFixed(2),
            cy: py.toFixed(2),
            r: radius,
          });
        }
        sampleNode.append(svgNode("title", {}, `${item.label || item.key} · ` +
          `${new Date(point.time).toISOString()} · ${point.value} ${unit}` +
          `${sampleInfo.symbols ? ` ${sampleInfo.originLabel || ""}` : ""}`));
        if (onPointClick) {
          sampleNode.addEventListener("click", event => {
            event.stopPropagation();
            onPointClick(item, point);
          });
        }
        pointNodes.push(sampleNode);
      }
    }
  }
  for (const [key, entry] of state.series) {
    if (!activeKeys.has(key)) {
      entry.path.remove();
      entry.circle.remove();
      entry.trendPath.remove();
      state.series.delete(key);
    }
  }
  state.sampleLayer.replaceChildren(...pointNodes);

  const visibleEvents = allEvents.filter(event =>
    event.at >= xMin && event.at <= xMax);
  renderEvents(svg, state, visibleEvents, {
    left, top, plotBottom, plotRight, plotWidth, x,
  }, eventLabels);
}
