// One in-flight frame and one replaceable pending frame. Only numerical
// display data crosses the worker boundary. Evidence stays in History.
let worker, active, pending, timeout;
let disabled = false;
let previous = new Map();

export function invalidateFrame() {
  pending = null;
  if (active) active.obsolete = true;
}

function fail() {
  clearTimeout(timeout);
  disabled = true;
  worker?.terminate();
  worker = null;
  previous.clear();
  const current = pending || active;
  active = pending = null;
  if (current && !current.obsolete) current.fallback();
}

export function canPlotOffThread() {
  if (disabled || !globalThis.Worker || !globalThis.OffscreenCanvas) return false;
  if (worker) return true;
  try {
    worker = new Worker(new URL("./history-worker.js", import.meta.url),
      {type: "module", name: "history-plot"});
    worker.onerror = worker.onmessageerror = fail;
    worker.onmessage = ({data}) => {
      clearTimeout(timeout);
      try {
        if (!active.obsolete && active.canvas.isConnected) {
          const {canvas} = active;
          canvas.width = data.bitmap.width;
          canvas.height = data.bitmap.height;
          canvas.getContext("2d").drawImage(data.bitmap, 0, 0);
          active.complete(data);
        }
      } catch {
        fail();
        return;
      } finally {
        data.bitmap.close();
      }
      active = null;
      if (pending) dispatch();
    };
    return true;
  } catch {
    fail();
    return false;
  }
}

// Reuse only an exactly matching suffix of the previous window. Corrections,
// time shifts, changed qualifications and full replacements are safe.
function delta(values, old) {
  let offset = 0, kept = 0;
  if (old && values.length) {
    while (offset < old.length && old[offset] < values[0]) offset += 3;
    while (kept < values.length && Object.is(old[offset + kept], values[kept])) kept++;
    kept -= kept % 3;
  }
  return {offset, kept, tail: values.slice(kept)};
}

function dispatch() {
  active = pending;
  pending = null;
  const next = new Map();
  const layers = active.frame.layers.map(({key, values, ...style}) => {
    next.set(key, values);
    return {key, ...style, ...delta(values, previous.get(key))};
  });
  previous = next;
  timeout = setTimeout(fail, 5000);
  try {
    worker.postMessage({...active.frame, layers}, layers.map(layer => layer.tail.buffer));
  } catch {
    fail();
  }
}

export function drawFrame(svg, frame, complete, fallback) {
  const host = document.createElementNS(svg.namespaceURI, "foreignObject");
  host.setAttribute("width", frame.dims.width);
  host.setAttribute("height", frame.dims.height);
  host.setAttribute("pointer-events", "none");
  const canvas = document.createElement("canvas");
  canvas.style.width = canvas.style.height = "100%";
  canvas.style.display = "block";
  host.append(canvas);
  svg.append(host);
  pending = {frame, canvas, complete, fallback};
  if (!active) dispatch();
}
