// Display only. Never use formatted strings as measurement evidence.
import {powerSignClass, quantityOf} from "./color-semantics.js";
export function signedQuantity(name, unit) {
  if (name === "configured_capacity") return false;
  if (name?.includes("estimated_reactive_power")) return false;
  return unit === "var" || unit === "kWh" || unit === "W" ||
    name?.includes("reactive_power") || name?.includes("difference") ||
    name?.includes("power_factor") || name?.includes("calculated_pf") ||
    name === "battery1_current";
}
export function formatValue(value, name = "", unit = "", signed = signedQuantity(name, unit)) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "number" || !Number.isFinite(value)) return "INVALID";
  let digits = 2;
  if (/power_factor|calculated_pf/.test(name)) digits = 3;
  else if (/apparent_power/.test(name) || unit === "VA") digits = 1;
  else if (unit === "W" || unit === "var" || unit === "%") digits = 0;
  else if (unit === "V") digits = 1;
  else if (unit === "A" || unit === "Hz") digits = 2;
  else if (unit === "°C") digits = 1;
  const formatted = value.toFixed(digits);
  return signed && value > 0 ? `+${formatted}` : formatted;
}
export function signClass(value, name, unit) {
  // Only active power carries the red/green arithmetic-sign convention. Other
  // quantities keep their normal readable text colour.
  if (value == null || quantityOf(name, unit) !== "active") return "";
  return powerSignClass(value).replace("power-", "");
}
