// All numerical evidence originates in SQLite through this versioned API.
async function get(path, signal, headers = undefined) {
  const response = await fetch(path, { signal, credentials: "same-origin",
    ...(headers ? {headers} : {}) });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
const path = id => `/api/v1/devices/${encodeURIComponent(id)}`;
export const version = () => get("/api/v1/version");
export const application = () => get("/api/v1/application");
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

async function postJson(path, body = undefined, trace = null) {
  const response = await fetch(path, {
    method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json", ...(trace ? {"X-Control-Trace": trace} : {})},
    body: JSON.stringify(body || {}),
  });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
async function recordingPost(path, body = {}) {
  const response = await fetch(path, {
    method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  let payload = null;
  try { payload = await response.json(); } catch {}
  if (!response.ok) {
    const error = new Error(payload?.error_message ||
      `${response.status} ${response.statusText || "request failed"}`);
    error.category = payload?.error_category || "request_failed";
    error.status = response.status;
    throw error;
  }
  return payload;
}
export const controlInventory = (id, signal) => get(
  `/api/v1/control/inventory/${encodeURIComponent(id)}`, signal);
export const controlProfiles = signal => get("/api/v1/control/profiles", signal);
export const controlProfile = (name, signal) => get(
  `/api/v1/control/profiles/${encodeURIComponent(name)}`, signal);
export const controlProfileSave = body => postJson("/api/v1/control/profiles", body);
export const controlProfileCompare = body => postJson(
  "/api/v1/control/profiles/compare", body);
export const controlProfileReproduce = (name, body) => postJson(
  `/api/v1/control/profiles/${encodeURIComponent(name)}/reproduce`, body);
export const controlProfileReproduceTransfer = (name, deviceId) => postJson(
  `/api/v1/control/profiles/${encodeURIComponent(name)}/reproduce/transfer?` +
  new URLSearchParams({device_id: deviceId}), {});
export const emsSupervisedRegulation = (id, signal) => get(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/supervised-regulation`, signal);
export const emsSupervisedRegulationTransfer = id => postJson(
  `/api/v1/ems/devices/${encodeURIComponent(id)}/supervised-regulation/transfer`, {});
export const emsStatus = signal => get("/api/v1/ems/status", signal);
export const emsRecordingStatus = signal => get("/api/v1/ems/recording", signal);
export const emsRecordingSessions = (limit = 25, signal) => get(
  `/api/v1/ems/recording/sessions?limit=${encodeURIComponent(limit)}`, signal);
export const emsRecordingStart = body => recordingPost(
  "/api/v1/ems/recording/start", body);
export const emsRecordingStop = () => recordingPost(
  "/api/v1/ems/recording/stop", {});
const controlPath = id => `/api/v1/ems/devices/${encodeURIComponent(id)}/control`;
export const interactiveControlState = (id, signal) => get(controlPath(id), signal);
export const interactiveControlSession = (id, body = {}) =>
  postJson(`${controlPath(id)}/session`, body);
export const interactiveControlAuthorization = (id, body) =>
  postJson(`${controlPath(id)}/authorization`, body);
export const interactiveControlAuthorizationRevoke = id =>
  postJson(`${controlPath(id)}/authorization/revoke`, {});
export const interactiveControlRestorationAuthorization = (id, body) =>
  postJson(`${controlPath(id)}/authorization/restore`, body);
export const interactiveControlReconcile = (id, trace) =>
  postJson(`${controlPath(id)}/reconcile`, {}, trace);
export const interactiveControlPropose = (id, values, trace) =>
  postJson(`${controlPath(id)}/propose`, {values}, trace);
export const interactiveControlReview = (id, trace) =>
  postJson(`${controlPath(id)}/review`, {}, trace);
export const interactiveControlApply = (id, trace) =>
  postJson(`${controlPath(id)}/apply`, {}, trace);
export const interactiveControlRestore = (id, trace) =>
  postJson(`${controlPath(id)}/restore`, {}, trace);
export const interactiveControlEnd = (id, body = {}, trace) =>
  postJson(`${controlPath(id)}/session/end`, body, trace);
export const interactiveControlResearchEnvelope = (id, body) =>
  postJson(`${controlPath(id)}/research-envelope`, body);
export const interactiveControlPresets = (id, signal) =>
  get(`${controlPath(id)}/presets`, signal);
export const interactiveControlPresetActivate = (id, presetId) =>
  postJson(`${controlPath(id)}/presets/${encodeURIComponent(presetId)}/activate`,
    {confirmed: true});
export const interactiveControlPresetCancel = (id, presetId) =>
  postJson(`${controlPath(id)}/presets/${encodeURIComponent(presetId)}/cancel`, {});
export const controlEvents = (id, start, end, signal) => get(
  `/api/v1/devices/${encodeURIComponent(id)}/control-events?${new URLSearchParams({
    ...(start ? {start} : {}), ...(end ? {end} : {}), limit: 500,
  })}`, signal);
export const activityLog = (params, signal) => get(
  `/api/v1/activity?${new URLSearchParams(params)}`, signal);
export const systemLog = (params, signal) => get(
  `/api/v1/system-log?${new URLSearchParams(params)}`, signal);
export const systemLogHealth = (signal) => get("/api/v1/system-log/health", signal);
export const storageOverview = (signal) => get("/api/v1/storage/overview", signal);
export async function systemLogExport(params) {
  const response = await fetch(`/api/v1/system-log?${new URLSearchParams(params)}`, {
    credentials: "same-origin"});
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  const disposition = response.headers.get("Content-Disposition") || "";
  const match = /filename="([^"]+)"/.exec(disposition);
  const blob = await response.blob();
  return {blob, filename: match ? match[1] :
    `ari-sofar-system-log.${params.format || "txt"}`};
}
export async function activityExport(params) {
  const response = await fetch(`/api/v1/activity?${new URLSearchParams(params)}`, {
    credentials: "same-origin"});
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  const disposition = response.headers.get("Content-Disposition") || "";
  const match = /filename="([^"]+)"/.exec(disposition);
  const blob = await response.blob();
  return {blob, filename: match ? match[1] :
    `ari-sofar-activity.${params.format || "csv"}`};
}
