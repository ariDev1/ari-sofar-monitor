import {rollingTrend, monotonePath} from "./trend.js";

let cache = new Map();
let canvas;
function restore({key, offset, kept, tail}) {
  const values = new Float64Array(kept + tail.length);
  if (kept) values.set(cache.get(key).subarray(offset, offset + kept));
  values.set(tail, kept);
  return values;
}

function marker(ctx, shape, px, py, radius, stroke) {
  ctx.beginPath();
  if (shape === "square") ctx.rect(px - radius, py - radius, 2 * radius, 2 * radius);
  else if (shape === "diamond") {
    const d = radius * Math.SQRT2;
    ctx.moveTo(px, py - d);
    ctx.lineTo(px + d, py);
    ctx.lineTo(px, py + d);
    ctx.lineTo(px - d, py);
    ctx.closePath();
  } else ctx.arc(px, py, radius, 0, 2 * Math.PI);
  ctx.fill();
  if (stroke) ctx.stroke();
}

self.onmessage = ({data: frame}) => {
  const {dims, start, end, minimum, maximum, scale, trend} = frame;
  const width = Math.ceil(dims.width * scale), height = Math.ceil(dims.height * scale);
  if (!canvas || canvas.width !== width || canvas.height !== height)
    canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  const x = t => dims.plotLeft + Math.max(0, Math.min(1, (t-start)/(end-start))) * dims.plotWidth;
  const y = v => dims.plotBottom - (v-minimum)/(maximum-minimum) * dims.plotHeight;
  const clamp = v => Math.max(dims.plotTop, Math.min(dims.plotBottom - 2, v));
  const next = new Map();
  let shortTrend = false;
  for (const layer of frame.layers) {
    const {color, shape, gapSeconds, diagnostic, dashed, selected} = layer;
    const values = restore(layer);
    next.set(layer.key, values);
    ctx.save();
    ctx.strokeStyle = color;
    if (frame.trace) {
      ctx.setLineDash(diagnostic ? [3,3] : dashed ? [5,3] : []);
      ctx.beginPath();
      let previousTime = null, previousValue = null;
      for (let i = 0; i < values.length; i += 3) {
        const time = values[i], value = values[i+1];
        // Missing measurements are NaN barriers: never draw them as zero and
        // never connect a trace across them.
        if (!Number.isFinite(time) || !Number.isFinite(value)) {
          previousTime = null;
          previousValue = null;
          continue;
        }
        const px = x(time), py = clamp(y(value));
        if (previousTime === null || time - previousTime > gapSeconds * 1000) {
          ctx.moveTo(px, py);
        } else {
          ctx.lineTo(px, clamp(y(previousValue)));
          ctx.lineTo(px, py);
        }
        previousTime = time;
        previousValue = value;
      }
      ctx.stroke();
    }
    if (trend && values.length) {
      const points = [];
      for (let i = 0; i < values.length; i += 3) {
        if (!Number.isFinite(values[i])) continue;
        points.push({time: values[i], value: values[i+1]});
      }
      const line = rollingTrend(points, {...trend, gapSeconds, minSamples: 3});
      if (line.length > 1) {
        ctx.setLineDash(diagnostic ? [3,3] : dashed ? [4,3] : []);
        ctx.stroke(new Path2D(monotonePath(line, {x, y, gapSeconds, clamp}).d));
      } else shortTrend = true;
    }
    if (frame.samples) {
      ctx.setLineDash([]);
      ctx.lineWidth = 1.4;
      ctx.fillStyle = shape === "ring" ? frame.inset : color;
      for (let i = 0; i < values.length; i += 3) {
        const time = values[i], value = values[i+1];
        if (!Number.isFinite(time) || !Number.isFinite(value)) continue;
        const picked = i === selected * 3;
        ctx.globalAlpha = picked ? 1 : trend ? .5 : values[i+2] ? .35 : 1;
        ctx.strokeStyle = picked ? frame.text : color;
        const radius = picked ? (trend ? 5.5 : 5) : layer.radius * (trend ? .62 : 1);
        marker(ctx, shape, x(time), clamp(y(value)), radius, picked || shape === "ring");
      }
    }
    ctx.restore();
  }
  cache = next;
  const bitmap = canvas.transferToImageBitmap();
  self.postMessage({bitmap, shortTrend}, [bitmap]);
};
