// All numerical evidence originates in SQLite through this versioned API.
async function get(path, signal, headers = undefined) {
  const response = await fetch(path, { signal, credentials: "same-origin",
    ...(headers ? {headers} : {}) });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json();
}
const conditionalCache = new Map();
export function clearConditionalCache(prefix = "") {
  for (const key of [...conditionalCache.keys()]) {
    if (!prefix || key.startsWith(prefix)) conditionalCache.delete(key);
  }
}
async function getConditional(path, signal, key = path) {
  const cached = conditionalCache.get(key);
  const headers = cached?.etag ? {"If-None-Match": cached.etag} : undefined;
  const response = await fetch(path, {
    signal, credentials: "same-origin",
    ...(headers ? {headers} : {}),
  });
  if (response.status === 304 && cached) {
    return {data: cached.data, etag: cached.etag, notModified: true};
  }
  if (response.status === 304) {
    throw new Error("304 without conditional cache entry");
  }
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  const data = await response.json();
  const etag = response.headers.get("ETag");
  if (etag) conditionalCache.set(key, {etag, data});
  return {data, etag, notModified: false};
}
const path = id => `/api/v1/devices/${encodeURIComponent(id)}`;
export const version = () => get("/api/v1/version");
export const application = () => get("/api/v1/application");
export const storageStatus = (signal) => get("/api/v1/storage", signal);
export const acquisitionState = (id, signal) => get(`${path(id)}/acquisition`, signal);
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
let registryCache = null;
export async function registry(signal, {fresh = false} = {}) {
  if (!fresh && registryCache && Date.now() - registryCache.at < 30000)
    return registryCache.value;
  const value = await get("/api/v1/devices", signal);
  registryCache = {at: Date.now(), value};
  return value;
}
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
export const localHistory = (id, {start, end, channels = [], limit = 1000,
  after = null, includeRaw = false} = {}, signal) => {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  for (const channel of channels) params.append("channel", channel);
  params.set("limit", String(limit));
  if (after != null) params.set("after", String(after));
  if (includeRaw) params.set("include_raw", "1");
  return get(`${path(id)}/local-history?${params}`, signal);
};
export const startRecordingSession = (body, id = "inverter_home") =>
  postJson(`${path(id)}/recording-sessions/start`, body);
export const stopRecordingSession = (sessionId, id = "inverter_home") =>
  postJson(`${path(id)}/recording-sessions/stop`,
    sessionId ? {session_id: sessionId} : {});
export const diagnosticHistory = (id, kind, field, start, end, signal) => get(
  `${path(id)}/diagnostic-history?${new URLSearchParams({kind, field, start, end})}`, signal);
export const auxiliarySnapshots = (id, limit = null) => get(
  `${path(id)}/auxiliary/snapshots${limit ? `?limit=${encodeURIComponent(limit)}` : ""}`);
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
function emsControllerUrl(path, deviceId = null, params = null) {
  const query = new URLSearchParams(params || {});
  if (deviceId) query.set("device_id", String(deviceId));
  const suffix = query.toString();
  return suffix ? `${path}?${suffix}` : path;
}
export const emsControllerStatus = (signal, limit = 20, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/status", deviceId, {limit}), signal);
export const emsControllerEvents = (limit = 50, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/events", deviceId, {limit}));
export const emsControllerConfiguration = (
  signal, headers, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/configuration", deviceId),
  signal, headers);
export const emsControllerControl = (signal, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/control", deviceId), signal);
export const emsControllerEmonioMeasurement = (signal, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/measurements/emonio", deviceId),
  signal);
export const emsControllerProfiles = (signal, deviceId = null) => get(
  emsControllerUrl("/api/v1/ems-controller/profiles", deviceId), signal);
async function emsControllerProfileRequest(path, {
  method, body, deviceId = null,
} = {}) {
  const response = await fetch(emsControllerUrl(path, deviceId), {
    method, credentials: "same-origin",
    headers: body !== undefined ? {"Content-Type": "application/json"} : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    const message =
      (typeof data?.error?.message === "string" && data.error.message.trim()) ||
      (typeof data?.message === "string" && data.message.trim()) ||
      (response.status === 409
        ? "Operating profile request was refused."
        : "Operating profile request failed. Please try again.");
    throw new Error(message);
  }
  if (!data || typeof data !== "object") {
    throw new Error("Operating profile response was invalid. Please try again.");
  }
  return data;
}
export const emsControllerProfileSave = (payload, deviceId = null) =>
  emsControllerProfileRequest("/api/v1/ems-controller/profiles", {
    method: "PUT", body: payload, deviceId,
  });
export const emsControllerProfileDelete = (name, deviceId = null) =>
  emsControllerProfileRequest(
    `/api/v1/ems-controller/profiles/${encodeURIComponent(name)}`,
    {method: "DELETE", deviceId});
export async function emsControllerSaveConfiguration(
  payload, deviceId = null) {
  const response = await fetch(
    emsControllerUrl("/api/v1/ems-controller/configuration", deviceId), {
      method: "PUT", credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
  const text = await response.text();
  let data = null;
  try { data = JSON.parse(text); } catch { data = null; }
  if (!response.ok) {
    const message = data?.error?.message || data?.message || text ||
      `HTTP ${response.status}`;
    throw new Error(message);
  }
  return data;
}
export async function emsControllerAction(
  action, payload = {}, deviceId = null) {
  const response = await fetch(
    emsControllerUrl(
      `/api/v1/ems-controller/actions/${encodeURIComponent(action)}`,
      deviceId), {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload || {}),
    });
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) {
    const message =
      (typeof data?.error?.message === "string" && data.error.message.trim()) ||
      (typeof data?.message === "string" && data.message.trim()) ||
      (response.status === 409
        ? "EMS action was refused by the controller."
        : "EMS action could not be completed. Please try again.");
    throw new Error(message);
  }
  return data;
}

const controlPath = id => `/api/v1/ems/devices/${encodeURIComponent(id)}/control`;
export const interactiveControlState = (id, signal) => get(controlPath(id), signal);
export async function interactiveControlSummary(id, signal = undefined,
                                                {force = false} = {}) {
  const path = `${controlPath(id)}?view=summary`;
  if (force) clearConditionalCache(path);
  return getConditional(path, signal, path);
}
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

async function controlTransferJson(path, {method = "GET", body} = {}) {
  const response = await fetch(path, {
    method, credentials: "same-origin",
    headers: body !== undefined ? {"Content-Type": "application/json"} : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) {
    const message =
      (typeof data?.error?.message === "string" && data.error.message.trim()) ||
      (typeof data?.message === "string" && data.message.trim()) ||
      (response.status === 409
        ? "Settings need fresh review before transfer."
        : "Transfer request failed. Please try again.");
    throw new Error(message);
  }
  if (!data || typeof data !== "object") {
    throw new Error("Transfer response was invalid. Please try again.");
  }
  return data;
}
export const interactiveControlEmsTransferPreview = id =>
  controlTransferJson(`${controlPath(id)}/ems-transfer`);
export const interactiveControlEmsTransfer = (id, body) =>
  controlTransferJson(`${controlPath(id)}/ems-transfer`, {method: "POST", body});

export const interactiveControlPropose = (id, values, trace) =>
  postJson(`${controlPath(id)}/propose`, {values}, trace);
export const interactiveControlReview = (id, trace) =>
  postJson(`${controlPath(id)}/review`, {}, trace);
export const interactiveControlApply = (id, trace, guard = {}) => {
  if (!guard || typeof guard.expected_review_id !== "string" ||
      !guard.expected_review_id.trim() ||
      typeof guard.expected_session_id !== "string" ||
      !guard.expected_session_id.trim()) {
    throw new Error("Review and session binding are required before applying a physical command");
  }
  return postJson(`${controlPath(id)}/apply`, {
    expected_device_id: id,
    expected_review_id: guard.expected_review_id,
    expected_session_id: guard.expected_session_id,
  }, trace);
};
export const interactiveControlRestore = (id, trace) =>
  postJson(`${controlPath(id)}/restore`, {}, trace);
export const interactiveControlEnd = (id, body = {}, trace) =>
  postJson(`${controlPath(id)}/session/end`, body, trace);
export const interactiveControlResearchEnvelope = (id, body) =>
  postJson(`${controlPath(id)}/research-envelope`, body);
export const controlEvents = (id, start, end, signal) => get(
  `/api/v1/devices/${encodeURIComponent(id)}/control-events?${new URLSearchParams({
    ...(start ? {start} : {}), ...(end ? {end} : {}), limit: 500,
  })}`, signal);
export const activityLog = (params, signal) => get(
  `/api/v1/activity?${new URLSearchParams(params)}`, signal);
export const batteryEnergyBalance = (id, params, signal) => get(
  `${path(id)}/battery-energy-balance?${new URLSearchParams(params)}`, signal);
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
