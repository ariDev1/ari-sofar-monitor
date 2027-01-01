// Derived trace geometry and trend smoothing.
//
// Samples remain authoritative and are never modified: every function here
// consumes copies of stored points and returns display-only geometry. A gap
// larger than the caller's threshold always breaks the trace and resets the
// trend window, so nothing is drawn or smoothed across missing acquisition.

const DEFAULT_GAP_SECONDS = 5;
const DEFAULT_MIN_SAMPLES = 3;

function numericValue(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function normalize(points) {
  return (points || [])
    .map((point, index) => ({
      time: Number(point?.time),
      value: numericValue(point?.value),
      index,
    }))
    .filter(point => Number.isFinite(point.time))
    .sort((a, b) => a.time - b.time || a.index - b.index);
}

function isMeasured(point) {
  return point.value !== null && Number.isFinite(point.value);
}

function median(values) {
  const ordered = [...values].sort((a, b) => a - b);
  const middle = Math.floor(ordered.length / 2);
  return ordered.length % 2 ? ordered[middle] :
    (ordered[middle - 1] + ordered[middle]) / 2;
}

// Trailing-window trend. A value is produced only when the window holds at
// least `minSamples` contiguous stored samples; a gap clears the buffer first.
// `method` is "mean" (default) or "median" (robust mode for noisy channels).
export function rollingTrend(points, {
  windowSeconds = 15, method = "mean", gapSeconds = DEFAULT_GAP_SECONDS,
  minSamples = DEFAULT_MIN_SAMPLES,
} = {}) {
  const ordered = normalize(points);
  const windowMs = Math.max(0, Number(windowSeconds)) * 1000;
  const gapMs = Math.max(0, Number(gapSeconds)) * 1000;
  const buffer = [];
  const trend = [];
  let previousTime = null;
  for (const point of ordered) {
    if (!isMeasured(point)) {
      // A missing measurement is a hard discontinuity: no trend crosses it.
      buffer.length = 0;
      previousTime = null;
      continue;
    }
    if (previousTime !== null && point.time - previousTime > gapMs) buffer.length = 0;
    previousTime = point.time;
    buffer.push(point);
    // Half-open window (t - window, t]: at 1 Hz a 15 s window holds 15 samples.
    while (buffer.length && buffer[0].time <= point.time - windowMs) buffer.shift();
    if (buffer.length < minSamples) continue;
    const values = buffer.map(item => item.value);
    const value = method === "median" ? median(values) : mean(values);
    trend.push({time: point.time, value, count: buffer.length,
      from: buffer[0].time, label: method});
  }
  return trend;
}

function mean(values) {
  return values.reduce((total, value) => total + value, 0) / values.length;
}

// Step/hold trace: a stored sample holds its value until the next stored
// sample, so the connection is horizontal then vertical. A gap or a failed
// interval breaks the path into independent segments.
export function stepPath(points, {
  x, y, gapSeconds = DEFAULT_GAP_SECONDS, clamp = value => value,
} = {}) {
  const ordered = normalize(points);
  const gapMs = Math.max(0, Number(gapSeconds)) * 1000;
  const segments = [];
  let current = null;
  let previous = null;
  let count = 0;
  let missing = 0;
  for (const point of ordered) {
    if (!isMeasured(point)) {
      current = null;
      previous = null;
      missing++;
      continue;
    }
    const px = x(point.time), py = clamp(y(point.value));
    if (!current || (previous && point.time - previous.time > gapMs)) {
      current = [];
      segments.push(current);
    }
    current.push({x: px, y: py, time: point.time, value: point.value});
    previous = point;
    count++;
  }
  const commands = [];
  let breaks = 0;
  for (const segment of segments) {
    if (!segment.length) continue;
    commands.push(`M ${round(segment[0].x)} ${round(segment[0].y)}`);
    for (let index = 1; index < segment.length; index++) {
      commands.push(`H ${round(segment[index].x)}`);
      commands.push(`V ${round(segment[index].y)}`);
    }
    breaks += segment.length > 1 ? 1 : 0;
  }
  return {d: commands.join(" "), segments: segments.length, breaks,
    points: count, missing};
}

// Thin linear path; available for channels where a straight connection is a
// deliberate choice, never used as a substitute for a trend.
export function linePath(points, {
  x, y, gapSeconds = DEFAULT_GAP_SECONDS, clamp = value => value,
} = {}) {
  const ordered = normalize(points);
  const gapMs = Math.max(0, Number(gapSeconds)) * 1000;
  const commands = [];
  let previous = null;
  let segments = 0;
  let count = 0;
  let missing = 0;
  for (const point of ordered) {
    if (!isMeasured(point)) {
      previous = null;
      missing++;
      continue;
    }
    const px = round(x(point.time)), py = round(clamp(y(point.value)));
    if (!previous || point.time - previous.time > gapMs) {
      commands.push(`M ${px} ${py}`);
      segments++;
    } else commands.push(`L ${px} ${py}`);
    previous = point;
    count++;
  }
  return {d: commands.join(" "), segments, points: count, missing};
}

// Monotone cubic (Fritsch-Carlson) curve through derived trend points.
//
// The curve is display geometry for already calculated trend values: it passes
// exactly through every trend point, never overshoots between two adjacent
// values and never invents extrema. Gaps break it into independent segments, so
// no curve is drawn across missing acquisition. It is never used as evidence.
export function monotonePath(points, {
  x, y, gapSeconds = DEFAULT_GAP_SECONDS, clamp = value => value,
} = {}) {
  const ordered = normalize(points);
  const gapMs = Math.max(0, Number(gapSeconds)) * 1000;
  const runs = [];
  let current = [];
  let previous = null;
  let count = 0;
  let missing = 0;
  for (const point of ordered) {
    if (!isMeasured(point)) {
      if (current.length) runs.push(current);
      current = [];
      previous = null;
      missing++;
      continue;
    }
    if (previous && point.time - previous.time > gapMs) {
      if (current.length) runs.push(current);
      current = [];
    }
    current.push(point);
    previous = point;
    count++;
  }
  if (current.length) runs.push(current);
  const commands = [];
  for (const run of runs) {
    if (run.length === 1) {
      commands.push(`M ${round(x(run[0].time))} ${round(clamp(y(run[0].value)))}`);
      continue;
    }
    if (run.length === 2) {
      commands.push(`M ${round(x(run[0].time))} ${round(clamp(y(run[0].value)))}`);
      commands.push(`L ${round(x(run[1].time))} ${round(clamp(y(run[1].value)))}`);
      continue;
    }
    const slopes = run.map((point, index) => {
      if (index === 0) return (run[1].value - point.value) / seconds(run[1], point);
      if (index === run.length - 1)
        return (point.value - run[index - 1].value) / seconds(point, run[index - 1]);
      const before = (point.value - run[index - 1].value) / seconds(point, run[index - 1]);
      const after = (run[index + 1].value - point.value) / seconds(run[index + 1], point);
      if (before * after <= 0) return 0;
      const slope = (before + after) / 2;
      const alpha = slope / before, beta = slope / after;
      const magnitude = Math.hypot(alpha, beta);
      const limit = magnitude > 3 ? 3 / magnitude : 1;
      return slope * limit;
    });
    commands.push(`M ${round(x(run[0].time))} ${round(clamp(y(run[0].value)))}`);
    for (let index = 1; index < run.length; index++) {
      const first = run[index - 1], second = run[index];
      const delta = seconds(second, first);
      const c1 = [first.time + delta / 3, first.value + slopes[index - 1] * delta / 3];
      const c2 = [second.time - delta / 3, second.value - slopes[index] * delta / 3];
      commands.push(`C ${round(x(c1[0]))} ${round(clamp(y(c1[1])))} ` +
        `${round(x(c2[0]))} ${round(clamp(y(c2[1])))} ` +
        `${round(x(second.time))} ${round(clamp(y(second.value)))}`);
    }
  }
  return {d: commands.join(" "), segments: runs.length, points: count, missing};
}

function seconds(later, earlier) {
  return Math.max(1e-9, (later.time - earlier.time) / 1000);
}

// Derived increments between consecutive counter observations. Negative
// changes are reported as reset/rollover and excluded from the plotted
// increments; gaps break the series instead of being bridged.
export function counterIncrements(points, {gapSeconds = 900} = {}) {
  const ordered = normalize(points);
  const gapMs = Math.max(0, Number(gapSeconds)) * 1000;
  const increments = [];
  let previous = null;
  for (const point of ordered) {
    if (!isMeasured(point)) {
      increments.push({time: point.time, value: null, state: "missing",
        previous: previous ? previous.time : null});
      previous = null;
      continue;
    }
    if (!previous) {
      previous = point;
      continue;
    }
    if (point.time - previous.time > gapMs) {
      increments.push({time: point.time, value: null, state: "gap",
        previous: previous.time});
    } else {
      const delta = point.value - previous.value;
      if (delta < 0) {
        increments.push({time: point.time, value: null, state: "reset_or_rollover",
          previous: previous.time, delta});
      } else {
        increments.push({time: point.time, value: delta, state: "increment",
          previous: previous.time});
      }
    }
    previous = point;
  }
  return increments;
}

function round(value) {
  return Math.round(Number(value) * 100) / 100;
}
