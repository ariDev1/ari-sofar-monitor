// All numerical evidence originates in SQLite through this versioned API.
async function get(path, signal) {
  const response = await fetch(path, { signal, credentials: "same-origin" });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
const path = id => `/api/v1/devices/${encodeURIComponent(id)}`;
export const version = () => get("/api/v1/version");
export const registry = () => get("/api/v1/devices");
export const latest = (id, signal) => get(`${path(id)}/latest`, signal);
export const diagnostic = (id, signal) => get(`${path(id)}/diagnostics`, signal);
export const raw = (id, cycle, block, signal) => get(
  `${path(id)}/raw?${new URLSearchParams({ ...(cycle ? {cycle_id: cycle} : {}), block })}`, signal);
export const catalogue = (id, signal) => get(`${path(id)}/catalogue`, signal);
export const sample = (id, measurementId, signal) => get(`${path(id)}/samples/${measurementId}`, signal);
export const cycle = (id, cycleId, signal) => get(`${path(id)}/cycles/${encodeURIComponent(cycleId)}`, signal);
export const history = (id, channel, start, end, limit, cursor, signal) => get(
  `${path(id)}/history?${new URLSearchParams({channel, start, end, limit, cursor})}`, signal);
export const energy = (id, channel, start, end) => get(
  `${path(id)}/energy?${new URLSearchParams({channel, start, end})}`);
export const series = (id, channel, start, end, limit = 1200, cursor = {}, signal) => get(
  `${path(id)}/history/series?${new URLSearchParams({channel, start, end, limit, ...cursor})}`, signal);
export const auxiliarySnapshots = id => get(`${path(id)}/auxiliary/snapshots`);
export const auxiliarySnapshot = (id, snapshotId) => get(
  `${path(id)}/auxiliary/snapshots/${encodeURIComponent(snapshotId)}`);
export const auxiliaryComparison = () => get("/api/v1/auxiliary/comparison");
export const auxiliaryCounterIncrements = (id, start, end) => get(
  `${path(id)}/auxiliary/counter-increments?${new URLSearchParams({
    start_snapshot: start, end_snapshot: end})}`);
