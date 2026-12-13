// Measurement colour semantics, aligned with the approved ARI palette.
//
// Four independent authorities (never conflated):
//   quantity identity  -> bar primary colour
//   phase/channel      -> headings, selectors, history series
//   active-power sign  -> numeric values and signed bar segments only
//   status/warning     -> operational condition (independent of power sign)

export const QUANTITY_VAR = Object.freeze({
  voltage: "var(--quantity-voltage)",
  current: "var(--quantity-current)",
  reactive: "var(--quantity-reactive)",
  apparent: "var(--quantity-apparent)",
  nonactive: "var(--quantity-nonactive)",
  pf: "var(--quantity-pf)",
  frequency: "var(--quantity-frequency)",
  soc: "var(--quantity-soc)",
  zero: "var(--quantity-zero)",
  neutral: "var(--muted)",
});
export const POWER_POSITIVE = "var(--power-positive)";
export const POWER_NEGATIVE = "var(--power-negative)";

const NOT_ACTIVE = /reactive|apparent|non_?active|power_factor|calculated_pf|pf_candidate/i;
export function isActivePower(name) {
  if (!name || NOT_ACTIVE.test(name)) return false;
  return /(^|_)active_power(_|$)/i.test(name) ||
    /_active_(phase_sum|difference)$/i.test(name) ||
    /(^|_)power(_|$)/i.test(name) ||
    /combined_power$/i.test(name);
}
export function quantityOf(name, unit = "") {
  if (!name) return "neutral";
  if (isActivePower(name)) return "active";
  if (/voltage/i.test(name) || unit === "V" || unit === "mV") return "voltage";
  if (/current/i.test(name) || unit === "A" || unit === "mA") return "current";
  if (/reactive/i.test(name) || unit === "var") return "reactive";
  if (/non_?active/i.test(name)) return "nonactive";
  if (/apparent/i.test(name) || unit === "VA") return "apparent";
  if (/power_factor|_pf_|calculated_pf/i.test(name) || unit === "1") return "pf";
  if (/frequency/i.test(name) || unit === "Hz") return "frequency";
  if (/soc|soh/i.test(name)) return "soc";
  return "neutral";
}
export function quantityColor(nameOrQuantity, unit = "") {
  const key = QUANTITY_VAR[nameOrQuantity] ? nameOrQuantity :
    quantityOf(nameOrQuantity, unit);
  return QUANTITY_VAR[key] || QUANTITY_VAR.neutral;
}
export function powerSignClass(value) {
  if (value === null || value === undefined || value === "") return "";
  const number = Number(value);
  if (!Number.isFinite(number)) return "";
  return number > 0 ? "power-positive" : number < 0 ? "power-negative" : "power-zero";
}
export function powerSignName(value) {
  const klass = powerSignClass(value);
  return klass ? klass.replace("power-", "") : "";
}
