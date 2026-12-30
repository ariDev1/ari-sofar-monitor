// Shared Viewer telemetry freshness labels.
// Backend diagnostics (`web/snapshot_views.py`) is authoritative for
// `freshness_state`; these helpers only present that state consistently across
// status chips, panels and drawers without turning a device-refused limitation
// into either STALE or fully healthy ONLINE.
export function limitationLabels(source) {
  if (!source) return [];
  const labels = source.limitation_labels;
  if (Array.isArray(labels) && labels.length) {
    return labels.filter(label => typeof label === "string" && label.trim());
  }
  if (typeof source.limitation_label === "string" && source.limitation_label.trim())
    return [source.limitation_label];
  const raw = source.limitations;
  if (Array.isArray(raw)) {
    return raw.filter(item => typeof item === "string" && item.trim())
      .map(item => `${item.replaceAll("_", " ")} — telemetry degraded`);
  }
  return [];
}

export function limitationSummary(source) {
  const labels = limitationLabels(source);
  if (labels.length) return labels.join("; ");
  const blocks = source?.degraded_blocks;
  return Array.isArray(blocks) ? blocks.join(", ") : "";
}

export function isFreshWithLimitations(source) {
  if (!source) return false;
  if (source.freshness_state === "fresh_with_limitations") return true;
  if (source.fresh_with_limitations === true) return true;
  if (source.degraded === true && source.fresh !== false &&
      limitationLabels(source).length) return true;
  return source.fresh === true && limitationLabels(source).length > 0;
}

export function telemetryIsStale(status, snapshotOrCycle = null) {
  if (status && status.fresh === false) return true;
  const outcome = snapshotOrCycle?.communication_outcome ??
    snapshotOrCycle?.cycle?.communication_outcome ?? null;
  if (!outcome || outcome === "success") return false;
  if (outcome === "degraded" && isFreshWithLimitations(status)) return false;
  if (outcome === "degraded" &&
      snapshotOrCycle?.freshness_state === "fresh_with_limitations")
    return false;
  return true;
}
