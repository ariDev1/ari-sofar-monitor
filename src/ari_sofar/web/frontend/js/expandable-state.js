// Viewer-only in-memory state for expandable <details> rows inside
// Inverter Control. State is keyed by a stable block id and re-applied after
// periodic DOM re-renders. It is cleared when the selected device changes and
// resets on page reload; nothing is persisted to storage or sent to services.
const statesByDevice = new Map();
const globalStates = new Map();
const defaults = new Map();
let activeDevice = null;
let activeStates = new Map();
let applying = false;

function setOpen(details, value) {
  const target = Boolean(value);
  if (details.open === target) return;
  const previous = applying;
  applying = true;
  details.open = target;
  applying = previous;
}

function stateMapFor(scope) {
  return scope === "global" ? globalStates : activeStates;
}

export function bindExpandable(details, key, {
  defaultOpen = null, scope = "device",
} = {}) {
  if (!details || !key) return details;
  const stableKey = String(key);
  const resolvedScope = scope === "global" ? "global" : "device";
  if (!defaults.has(stableKey)) {
    defaults.set(stableKey,
      defaultOpen === null ? Boolean(details.open) : Boolean(defaultOpen));
  }
  const fallback = defaults.get(stableKey);
  details.dataset.expandableKey = stableKey;
  details.dataset.expandableBlock = stableKey;
  details.dataset.expandableScope = resolvedScope;
  const map = stateMapFor(resolvedScope);
  const stored = map.has(stableKey) ? map.get(stableKey) : fallback;
  setOpen(details, stored);
  if (details.dataset.expandableBound !== "true") {
    details.dataset.expandableBound = "true";
    details.addEventListener("toggle", () => {
      if (applying) return;
      stateMapFor(resolvedScope).set(stableKey, details.open);
    });
  }
  return details;
}

export function applyExpandableState(root = document) {
  const nodes = root?.querySelectorAll
    ? root.querySelectorAll("details[data-expandable-key]") : [];
  for (const node of nodes) {
    const key = node.dataset.expandableKey;
    const map = stateMapFor(node.dataset.expandableScope);
    const value = map.has(key) ? map.get(key) : defaults.get(key);
    if (value !== undefined) setOpen(node, value);
  }
}

export function setExpandableDevice(deviceId) {
  const next = deviceId === null || deviceId === undefined || deviceId === ""
    ? null : String(deviceId);
  const changed = activeDevice !== next;
  activeDevice = next;
  if (next === null) {
    activeStates = new Map();
  } else {
    if (!statesByDevice.has(next)) statesByDevice.set(next, new Map());
    activeStates = statesByDevice.get(next);
  }
  if (changed) applyExpandableState();
}
