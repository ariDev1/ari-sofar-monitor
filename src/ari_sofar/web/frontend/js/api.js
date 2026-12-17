// All numerical evidence originates in SQLite through this versioned API.
async function get(path, signal, headers = undefined) {
  const response = await fetch(path, { signal, credentials: "same-origin",
    ...(headers ? {headers} : {}) });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
const path = id => `/api/v1/devices/${encodeURIComponent(id)}`;
export const version = () => get("/api/v1/version");
export const storageStatus = () => get("/api/v1/storage");
export const acquisitionState = id => get(`${path(id)}/acquisition`);
export async function setAcquisition(id, action) {
  const response = await fetch(`${path(id)}/acquisition`, {
    method: "PUT", credentials: "same-origin",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action}),
  });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
export async function updateRetention(hours, confirm = false) {
  const response = await fetch("/api/v1/storage/retention", {
    method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({hours, confirm}),
  });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
export const registry = signal => get("/api/v1/devices", signal);
export const latest = (id, signal, {compact = false} = {}) => get(
  `${path(id)}/latest`, signal,
  compact ? {"X-ARI-SOFAR-View": "compact"} : undefined);
export const diagnostic = (id, signal) => get(`${path(id)}/diagnostics`, signal);
export const raw = (id, cycle, block, signal) => get(
  `${path(id)}/raw?${new URLSearchParams({ ...(cycle ? {cycle_id: cycle} : {}), block })}`, signal);
export const catalogue = (id, signal) => get(`${path(id)}/catalogue`, signal);
export const sample = (id, measurementId, signal) => get(`${path(id)}/samples/${measurementId}`, signal);
export const calculatedSample = (id, blockId, channel, signal) => get(
  `${path(id)}/calculated-samples/${blockId}?${new URLSearchParams({channel})}`, signal);
export const cycle = (id, cycleId, signal) => get(`${path(id)}/cycles/${encodeURIComponent(cycleId)}`, signal);
export const energy = (id, channel, start, end) => get(
  `${path(id)}/energy?${new URLSearchParams({channel, start, end})}`);
export const series = (id, channel, start, end, limit = 1200, cursor = {}, signal) => get(
  `${path(id)}/history/series?${new URLSearchParams({channel, start, end, limit, ...cursor})}`, signal);
export const diagnosticHistory = (id, kind, field, start, end, signal) => get(
  `${path(id)}/diagnostic-history?${new URLSearchParams({kind, field, start, end})}`, signal);
export const auxiliarySnapshots = id => get(`${path(id)}/auxiliary/snapshots`);
export const auxiliarySnapshot = (id, snapshotId) => get(
  `${path(id)}/auxiliary/snapshots/${encodeURIComponent(snapshotId)}`);
export const auxiliaryComparison = () => get("/api/v1/auxiliary/comparison");
export const auxiliaryCounterIncrements = (id, start, end) => get(
  `${path(id)}/auxiliary/counter-increments?${new URLSearchParams({
    start_snapshot: start, end_snapshot: end})}`);
const meterPath = id => `/api/v1/meters/${encodeURIComponent(id)}`;
export const meters = () => get("/api/v1/meters");
export const meterLatest = (id, signal) => get(`${meterPath(id)}/latest`, signal);
export const meterHistory = (id, channel, start, end, limit = 600, cursor = null, signal) => get(
  `${meterPath(id)}/history?${new URLSearchParams({
    channel, start, end, limit, ...(cursor ? {cursor} : {})})}`, signal);
export const meterSessions = (id, limit = 20) => get(`${meterPath(id)}/sessions?limit=${limit}`);
export const meterFrames = (id, sessionId, limit = 200) => get(
  `${meterPath(id)}/frames?${new URLSearchParams({
    limit, ...(sessionId ? {session_id: sessionId} : {})})}`);
export const meterExchanges = (id, sessionId, limit = 200) => get(
  `${meterPath(id)}/exchanges?${new URLSearchParams({
    limit, ...(sessionId ? {session_id: sessionId} : {})})}`);
export const extendedDiagnostics = (id, signal) => get(
  `/api/v1/devices/${encodeURIComponent(id)}/extended-diagnostics`, signal);
export const meterComparison = (id, start, end, tolerance = 2) => get(
  `/api/v1/meters/comparison?${new URLSearchParams({meter_id: id, start, end,
    tolerance_s: tolerance})}`);

export const emsStatus = signal => get("/api/v1/ems/status", signal);
export const emsLatest = (id, signal, {compact = false} = {}) => get(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/latest${compact ? "?compact=1" : ""}`,
  signal);
export const emsHistory = (id, start, end, {
  limit = 600, strategy = null, signal = undefined, afterFrameId = null,
} = {}) => get(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/history?${new URLSearchParams({
    start, end, limit, compact: 1, ...(strategy ? {strategy} : {}),
    ...(afterFrameId != null ? {after_frame_id: afterFrameId} : {}),
  })}`, signal);
export const emsComparison = (deviceA, deviceB, start = null, end = null,
  signal = undefined) => get(
  `/api/v1/ems/comparison?${new URLSearchParams({
    device_a: deviceA, device_b: deviceB,
    ...(start ? {start} : {}), ...(end ? {end} : {})})}`, signal);
export const emsAnnotations = id => get(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/annotations`);
export const controlReadiness = (id, signal) => get(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/control-readiness`, signal);
async function postJson(path, body = undefined) {
  const response = await fetch(path, {
    method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body || {}),
  });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
const controlPath = id => `/api/v1/ems/devices/${encodeURIComponent(id)}/control`;
export const interactiveControlState = (id, signal) => get(controlPath(id), signal);
export const interactiveControlSession = (id, body = {}) =>
  postJson(`${controlPath(id)}/session`, body);
export const interactiveControlAuthorization = (id, body) =>
  postJson(`${controlPath(id)}/authorization`, body);
export const interactiveControlAuthorizationRevoke = id =>
  postJson(`${controlPath(id)}/authorization/revoke`, {});
export const interactiveControlPropose = (id, values) =>
  postJson(`${controlPath(id)}/propose`, {values});
export const interactiveControlReview = id =>
  postJson(`${controlPath(id)}/review`, {});
export const interactiveControlApply = id =>
  postJson(`${controlPath(id)}/apply`, {});
export const interactiveControlRestore = id =>
  postJson(`${controlPath(id)}/restore`, {});
export const interactiveControlEnd = (id, body = {}) =>
  postJson(`${controlPath(id)}/session/end`, body);
export const interactiveControlResearchEnvelope = (id, body) =>
  postJson(`${controlPath(id)}/research-envelope`, body);
export const controlEvents = (id, start, end, signal) => get(
  `/api/v1/devices/${encodeURIComponent(id)}/control-events?${new URLSearchParams({
    ...(start ? {start} : {}), ...(end ? {end} : {}), limit: 500,
  })}`, signal);
