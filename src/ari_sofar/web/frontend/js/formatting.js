// Display only. Never use formatted strings as measurement evidence.
import {powerSignClass, quantityOf, electricalPresentation} from "./color-semantics.js";
const CANONICAL_UNITS = Object.freeze({
  w: "W", v: "V", a: "A", va: "VA", var: "var", wh: "Wh", kwh: "kWh",
  kw: "kW", mw: "MW", hz: "Hz", c: "°C", "°c": "°C", raw: "raw", pp: "pp",
  "%": "%",
});
export function normalizeUnit(unit) {
  if (unit === null || unit === undefined) return "";
  const text = String(unit).trim();
  if (!text) return "";
  const lowered = text.toLowerCase();
  if (CANONICAL_UNITS[lowered]) return CANONICAL_UNITS[lowered];
  if (/^code(\s+.*)?$/i.test(text))
    return `Code${text.slice(4)}`;
  return text;
}
export function signedQuantity(name, unit) {
  if (name === "configured_capacity") return false;
  if (name?.includes("estimated_reactive_power")) return false;
  return unit === "var" || unit === "kWh" || unit === "W" ||
    name?.includes("reactive_power") || name?.includes("difference") ||
    name?.includes("power_factor") || name?.includes("calculated_pf") ||
    name === "battery1_current" || name?.includes("pcu_selected_lv_current");
}
export function formatValue(value, name = "", unit = "", signed = signedQuantity(name, unit)) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "number" || !Number.isFinite(value)) return "INVALID";
  let digits = 2;
  if (/power_factor|calculated_pf/.test(name)) digits = 3;
  else if (/apparent_power/.test(name) || unit === "VA") digits = 1;
  else if (unit === "W" || unit === "var" || unit === "%") digits = 0;
  else if (unit === "V") digits = 1;
  else if (/pcu_.*lv_current/.test(name)) digits = 1;
  else if (unit === "A" || unit === "Hz") digits = 2;
  else if (unit === "°C") digits = 1;
  const formatted = value.toFixed(digits);
  return signed && value > 0 ? `+${formatted}` : formatted;
}
export function signClass(value, name, unit, measurement = null, options = {}) {
  // Legacy arithmetic helper retained for compatibility. Visual direction
  // classes are resolved through color-semantics.electricalPresentation().
  if (value == null || quantityOf(name, unit) !== "active") return "";
  if (measurement || options.stale) {
    return electricalPresentation(name, value, measurement, {unit, ...options}).colorClass;
  }
  return powerSignClass(value).replace("power-", "");
}
