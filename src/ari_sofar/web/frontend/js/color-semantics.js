// ARI Electrical Visualization Standard · shared presentation helpers.
//
// Reference: ARI Emonio Viewer v0.4.33 (commit e07a9f5), adopted for SOFAR.
// The helpers below separate the independent authorities:
//   quantity identity  -> voltage, current, reactive, apparent, PF, frequency
//   channel identity   -> L1/L2/L3/Total colors and marker shapes
//   active direction   -> boundary-dependent red/green/neutral (or neutral
//                         when the native sign convention is unvalidated)
//   quality            -> measured, zero, missing, invalid, stale, provisional
//
// They never alter measurement values or determine a physical direction from
// arithmetic sign alone; active-power direction is resolved per measurement
// boundary and preserves unvalidated boundaries as neutral with explicit
// qualification.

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

const QUANTITY_CLASS = Object.freeze({
  voltage: "electrical-voltage",
  current: "electrical-current",
  reactive: "electrical-reactive",
  apparent: "electrical-apparent",
  nonactive: "electrical-apparent",
  pf: "electrical-pf",
  frequency: "electrical-frequency",
  soc: "",
  neutral: "",
});

export const ELECTRICAL_CLASSES = Object.freeze([
  "electrical-value",
  "electrical-voltage",
  "electrical-current",
  "electrical-active-forward",
  "electrical-active-reverse",
  "electrical-active-zero",
  "electrical-reactive",
  "electrical-apparent",
  "electrical-pf",
  "electrical-frequency",
  "electrical-unavailable",
]);

// Channel identities are independent of directional active-power colors.
export const CHANNEL_MARKERS = Object.freeze({
  l1: "circle",
  l2: "square",
  l3: "diamond",
  total: "ring",
});

export function channelMarker(phase, group = "") {
  // Single-channel DC/battery/internal/counter/diagnostic domains are not
  // three-phase channels; they use the neutral circle.
  if (!["ac", "pv", "load"].includes(group)) return "circle";
  return CHANNEL_MARKERS[phase] || "circle";
}

const ACTIVE_POWER_BOUNDARIES = Object.freeze({
  inverter_ac: Object.freeze({
    name: "Inverter AC",
    colorDirection: true,
    forwardSign: 1,
    forwardLabel: "power supplied towards AC loads",
    reverseLabel: "power returned towards inverter",
    qualification: "Documented SOFAR output/discharge-positive convention; " +
      "consistent with stored operation; not independently meter-validated",
  }),
  battery: Object.freeze({
    name: "Battery",
    colorDirection: true,
    forwardSign: -1,
    forwardLabel: "discharging from battery",
    reverseLabel: "charging into battery",
    qualification: "SOFAR documents charge-positive/discharge-negative battery " +
      "power (0x0605/0x0606); observationally consistent with stored SOC and " +
      "lifetime counters; not independently meter-validated",
  }),
  pcu_lv: Object.freeze({
    name: "PCU low-voltage side",
    colorDirection: true,
    forwardSign: -1,
    forwardLabel: "discharging from PCU low-voltage side",
    reverseLabel: "charging into PCU low-voltage side",
    qualification: "SOFAR documents PCU low-side current/power " +
      "charge-positive/discharge-negative (0x602E/0x602F); selected-module " +
      "scope is not reconciled with aggregate battery charging power and is " +
      "not independently meter-validated",
  }),
  pv_dc: Object.freeze({
    name: "PV/DC input",
    colorDirection: true,
    forwardSign: 1,
    reverseSupported: false,
    forwardLabel: "energy drawn from the DC source",
    reverseLabel: "reverse DC input flow",
    qualification: "PV/DC input power is energy drawn from the DC source " +
      "(input designation, not automatically solar or purchased grid energy)",
  }),
  grid_pcc: Object.freeze({
    name: "Grid (PCC)",
    colorDirection: false,
    forwardLabel: "import from grid (native sign mapping unvalidated)",
    reverseLabel: "export towards grid (native sign mapping unvalidated)",
    qualification: "Native SOFAR PCC telemetry is documented as positive export / " +
      "negative import and the EMS normalizer inverts it to import-positive, but " +
      "the local import/export direction is not independently validated " +
      "(Emonio P3 PCC sign/phase/CT validation pending); directional colors withheld",
  }),
  load_eps: Object.freeze({
    name: "AC LOAD / EPS",
    colorDirection: false,
    forwardLabel: "load consumption (documented convention unvalidated)",
    reverseLabel: "power returned towards inverter (documented convention unvalidated)",
    qualification: "SOFAR documents AC LOAD/EPS consumption-positive/feedback-negative, " +
      "but the local sign and physical boundary are not independently validated " +
      "and negative samples have not been observed; directional colors withheld",
  }),
  unknown: Object.freeze({
    name: "Unassigned electrical point",
    colorDirection: false,
    forwardLabel: "forward active power (boundary unvalidated)",
    reverseLabel: "reverse active power (boundary unvalidated)",
    qualification: "Measurement boundary or direction convention is unvalidated; " +
      "directional colors withheld",
  }),
});

export function activePowerBoundary(name = "") {
  const n = String(name || "").toLowerCase();
  if (/^grid_active_power|^pcc_active_power|^pcc_(l[123])_active_power|^pcc_total_w$|^pcc_active_(phase_sum|difference)$/.test(n))
    return "grid_pcc";
  if (/^inverter_active_power|^inverter_(l[123])_active_power|^inverter_active_(phase_sum|difference)$/.test(n))
    return "inverter_ac";
  if (/^load_active_power|^load_(l[123])_active_power|^load_active_(phase_sum|difference)$|^load_power_w$|^active_power_load_system_reported$/.test(n))
    return "load_eps";
  if (/^battery1_power$|^battery_power_w$|^battery_charge_power_w$|^battery_discharge_power_w$/.test(n))
    return "battery";
  if (/^pcu_selected_lv_power_w$/.test(n))
    return "pcu_lv";
  if (/^pv[12]_power$|^pv_interface_combined_power$|^pv_power_w$/.test(n))
    return "pv_dc";
  return "unknown";
}

function finiteNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function activePowerDirection(name, value) {
  const boundary = activePowerBoundary(name);
  const meta = ACTIVE_POWER_BOUNDARIES[boundary];
  const number = finiteNumber(value);
  const arithmeticSign = number === null ? null :
    number > 0 ? "positive" : number < 0 ? "negative" : "zero";
  const base = {
    boundary,
    boundaryLabel: meta.name,
    arithmeticSign,
    value: number,
    qualification: meta.qualification,
    unvalidated: false,
    supportedDirection: Boolean(meta.colorDirection),
  };
  if (number === null) {
    return {
      ...base,
      state: "unavailable",
      role: "unavailable",
      token: "--electrical-unavailable",
      colorClass: "electrical-unavailable",
      label: "active power unavailable",
      accessibleLabel: `${meta.name} active power unavailable`,
    };
  }
  if (number === 0) {
    return {
      ...base,
      state: "zero",
      role: "zero",
      token: "--electrical-active-zero",
      colorClass: "electrical-active-zero",
      label: "zero active power",
      accessibleLabel: `${meta.name} active power is zero (neutral)`,
    };
  }
  if (!meta.colorDirection) {
    const signWord = arithmeticSign;
    const intended = signWord === "positive" && boundary === "load_eps" ? meta.forwardLabel :
      signWord === "negative" && boundary === "load_eps" ? meta.reverseLabel :
      boundary === "grid_pcc"
        ? "import/export direction unvalidated; native SOFAR sign preserved"
        : `direction unvalidated (${signWord})`;
    return {
      ...base,
      state: "unvalidated",
      role: "neutral",
      token: "--electrical-active-zero",
      colorClass: "electrical-active-zero",
      label: intended,
      unvalidated: true,
      accessibleLabel: `${meta.name} active power is ${signWord}; ${intended}. ` +
        meta.qualification,
    };
  }
  if (boundary === "pv_dc" && number < 0) {
    return {
      ...base,
      state: "neutral",
      role: "neutral",
      token: "--electrical-active-zero",
      colorClass: "electrical-active-zero",
      label: "reverse DC input flow is not supported or documented",
      unvalidated: true,
      accessibleLabel: `${meta.name} active power is negative; reverse DC input ` +
        `flow is not supported or documented; directional colors withheld`,
    };
  }
  const forward = number * meta.forwardSign > 0;
  const state = forward ? "forward" : "reverse";
  const token = forward ? "--electrical-active-forward" : "--electrical-active-reverse";
  const colorClass = forward ? "electrical-active-forward" : "electrical-active-reverse";
  const label = forward ? meta.forwardLabel : meta.reverseLabel;
  return {
    ...base,
    state,
    role: state,
    token,
    colorClass,
    label,
    accessibleLabel: `${meta.name} active power is ${arithmeticSign} ` +
      `(${number} W): ${label}. ${meta.qualification}`,
  };
}

// Kept for compatibility with small legacy callers; this is the arithmetic
// utility only—use activePowerDirection/electricalPresentation for colors.
export function powerSignClass(value) {
  const number = finiteNumber(value);
  if (number === null) return "";
  return number > 0 ? "power-positive" : number < 0 ? "power-negative" : "power-zero";
}

export function quantityColorClass(quantity) {
  return QUANTITY_CLASS[quantity] || "";
}

const DIAGNOSTIC_DISPLAY = measurement => Boolean(
  measurement?.diagnostic_display || measurement?.diagnostic_only ||
  measurement?.source === "diagnostic" ||
  measurement?.basis === "diagnostic_mask_unsupported_phase_active_power");

function isMissingValue(value, measurement, options = {}) {
  const text = options.valueText;
  if (typeof text === "string") {
    const clean = text.replace(/[*†≈\s]/g, "");
    if (clean === "—" || clean === "" || clean === "INVALID") return true;
  }
  if (options.unavailable === true) return true;
  if (measurement?.unavailable === true) return true;
  if (measurement?.quality === "invalid") return true;
  if (value === null || value === undefined || value === "") return true;
  if (typeof value === "number" && !Number.isFinite(value)) return true;
  if (typeof value === "string" && !Number.isFinite(Number(value)) &&
      options.unit !== "text") return true;
  if (measurement?.capability_status === "unsupported" &&
      !DIAGNOSTIC_DISPLAY(measurement)) return true;
  return false;
}

export function electricalPresentation(name, value, measurement = null, options = {}) {
  const unit = measurement?.unit ?? options.unit ?? "";
  const quantity = options.quantity || quantityOf(name, unit);
  const missing = isMissingValue(value, measurement, options);
  const stale = options.stale === true || measurement?.stale === true ||
    measurement?.quality === "stale" || measurement?.status === "stale";
  const direction = quantity === "active" ?
    activePowerDirection(name, missing ? null : value) : null;
  const muted = missing || stale;
  let className = "electrical-value";
  let colorClass = "";
  let token = null;
  if (muted) {
    colorClass = "electrical-unavailable";
    token = "--electrical-unavailable";
  } else if (direction) {
    colorClass = direction.colorClass;
    token = direction.token;
  } else {
    colorClass = quantityColorClass(quantity);
    token = colorClass ? {
      "electrical-voltage": "--electrical-voltage",
      "electrical-current": "--electrical-current",
      "electrical-reactive": "--electrical-reactive",
      "electrical-apparent": "--electrical-apparent",
      "electrical-pf": "--electrical-pf",
      "electrical-frequency": "--electrical-frequency",
    }[colorClass] || null : null;
  }
  if (colorClass) className += ` ${colorClass}`;
  return {
    name,
    value,
    unit,
    quantity,
    boundary: direction?.boundary || (quantity === "active" ? activePowerBoundary(name) : null),
    direction,
    missing,
    stale,
    muted,
    colorClass,
    className,
    token,
    label: direction?.label || "",
    qualification: direction?.qualification || "",
    accessibleLabel: direction?.accessibleLabel || "",
    unvalidated: Boolean(direction?.unvalidated),
  };
}

export function applyElectricalValue(element, info, {dataset = false} = {}) {
  if (!element || !info) return info;
  element.classList.remove(...ELECTRICAL_CLASSES);
  for (const token of info.className.split(/\s+/).filter(Boolean))
    element.classList.add(token);
  if (dataset) {
    element.dataset.quantity = info.quantity;
    if (info.boundary) element.dataset.powerBoundary = info.boundary;
    else delete element.dataset.powerBoundary;
    if (info.direction) {
      element.dataset.direction = info.direction.state;
      element.dataset.directionUnvalidated = info.direction.unvalidated ? "true" : "false";
    } else {
      delete element.dataset.direction;
      delete element.dataset.directionUnvalidated;
    }
    if (info.muted) element.dataset.electricalState = info.stale ? "stale" : "unavailable";
    else delete element.dataset.electricalState;
  }
  return info;
}

export function directionTitleQualifier(name, value, measurement = null, options = {}) {
  const info = electricalPresentation(name, value, measurement, options);
  if (!info.direction) return "";
  return info.direction.accessibleLabel;
}
