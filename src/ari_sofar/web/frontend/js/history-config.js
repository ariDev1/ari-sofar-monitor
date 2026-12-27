// Independent SOFAR channel mapping; unavailable quantities are never synthesized.
// Phase identity is read from the shared design tokens so the palette stays
// centrally defined; the established SOFAR phase meaning is unchanged.
// Tokens are resolved on access so a theme change immediately affects SVG
// attributes that cannot inherit CSS custom properties directly.
function token(name, fallback = "currentColor") {
  if (typeof document === "undefined") return fallback;
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(name).trim();
  return value || fallback;
}
export const COLORS = Object.freeze({
  get l1() { return token("--phase-l1"); },
  get l2() { return token("--phase-l2"); },
  get l3() { return token("--phase-l3"); },
  get total() { return token("--phase-total"); },
});
export const PHASES = ["l1", "l2", "l3", "total"];
// Single-channel, quantity-specific history keeps a stable series colour.
// Phase-resolved AC/DC history uses channel identity above.
const QUANTITY_TOKENS = Object.freeze({
  voltage: "--electrical-voltage", current: "--electrical-current",
  reactive: "--electrical-reactive", apparent: "--electrical-apparent",
  nonactive: "--electrical-apparent", pf: "--electrical-pf",
  frequency: "--electrical-frequency", soc: "--quantity-soc",
});
const FIELD_QUANTITY = Object.freeze({
  P: "active", Q: "reactive", U: "voltage", I: "current", S: "apparent",
  N: "nonactive", PF: "pf", f: "frequency", SOC: "soc",
});
export function seriesColor(group, field, phase, channel = "") {
  // Phase-resolved AC, DC-input and signed LOAD history keep channel identity
  // colors and marker shapes; active-power plots never use permanent
  // directional red/green for channels.
  if (group === "ac" || group === "pv" || group === "load")
    return COLORS[phase] || COLORS.total;
  if (group === "omarchy") {
    if (channel.startsWith("bms_") ||
        channel === "derived_bms_power_candidate")
      return token("--phase-l2") || COLORS.total;
    if (channel === "derived_soc_difference")
      return token("--phase-l3") || COLORS.total;
    if (channel.startsWith("integrated_"))
      return token("--quantity-soc") || COLORS.total;
    return token("--phase-total") || COLORS.total;
  }
  if (group === "counters") return token("--phase-total");
  const quantity = FIELD_QUANTITY[field];
  // Single-channel active power keeps one stable neutral channel identity
  // across sign changes; the numeric inspector carries directional colors.
  if (quantity === "active") return token("--phase-total");
  if (quantity && QUANTITY_TOKENS[quantity])
    return token(QUANTITY_TOKENS[quantity]) || COLORS.total;
  if (/voltage/i.test(channel)) return token("--electrical-voltage") || COLORS.total;
  if (/current/i.test(channel)) return token("--electrical-current") || COLORS.total;
  return token("--phase-total");
}
export const GROUPS = Object.freeze({
  ac: "Inverter AC / Grid (PCC)",
  pv: "DC input",
  battery: "Battery (inverter-reported)",
  omarchy: "Persistent Omarchy history (ARI)",
  load: "Signed AC LOAD",
  internal: "Internal (live)",
  bms: "Battery / BMS diagnostics",
  diag_internal: "Internal diagnostics",
  diag_system: "System diagnostics",
  counters: "Device energy counters",
});
export const FIELD_LABELS = Object.freeze({
  Q_EST: "|Q|est",
});
export function fieldLabel(field) {
  return FIELD_LABELS[field] || field;
}
export const FIELDS = Object.freeze({
  ac: ["P", "Q", "Q_EST", "U", "I", "S", "N", "PF", "f"],
  pv: ["P", "U", "I"],
  battery: ["P", "U", "I", "SOC", "SOH", "TEMP"],
  omarchy: ["SOC", "DSOC", "U", "I", "P", "TEMP", "SOH", "CAP",
    "ECHG", "EDIS", "ENET"],
  load: ["P"],
  internal: ["STATE", "BUS"],
  bms: ["SOC", "SOH", "U", "I", "CAP", "TEMP", "CLIMIT", "DLIMIT"],
  diag_internal: ["LEAK", "BAL", "IDC_R", "IDC_S", "IDC_T", "UDC_R", "UDC_S",
    "UDC_T", "BUSP", "BUSN", "LLC", "IBUCK"],
  diag_system: ["T_AMB", "T_HS", "T_MOD", "INSUL", "COUNTDOWN"],
  counters: ["PV_TODAY", "PV_TOTAL", "LOAD_TODAY", "LOAD_TOTAL",
    "PURCHASE_TODAY", "PURCHASE_TOTAL", "FEEDIN_TODAY", "FEEDIN_TOTAL",
    "CHG_TODAY", "CHG_TOTAL", "DIS_TODAY", "DIS_TOTAL"],
});
// Diagnostic history is read from persisted auxiliary evidence. Each field
// keeps its reviewed source identity and its honest semantic status.
export const DIAGNOSTIC_FIELDS = Object.freeze({
  bms: {
    SOC: {kind: "diagnostics_bms", field: "bms_soc", label: "BMS state of charge",
      unit: "%"},
    SOH: {kind: "diagnostics_bms", field: "bms_soh", label: "BMS state of health",
      unit: "%"},
    U: {kind: "diagnostics_bms", field: "bms_total_voltage",
      label: "BMS total voltage", unit: "V",
      note: "BMS voltage is a different measurement scope from the inverter battery interface."},
    I: {kind: "diagnostics_bms", field: "bms_total_current",
      label: "BMS total current", unit: "A",
      note: "Firmware-specific scaling is verified from the inverter response builder (V120005 x0.1 A, V112351 x0.01 A); current sign convention and measurement point remain unresolved."},
    CAP: {kind: "diagnostics_bms", field: "bms_realtime_capacity",
      label: "BMS reported capacity", unit: "unresolved",
      note: "Firmware-specific scaling is verified from the inverter response builder (V120005 x1, V112351 x0.1) but the physical unit is not established (0.1 % vs 0.1 Ah); the raw word is preserved and percent is never implied."},
    TEMP: {kind: "diagnostics_bms", field: "bms_cell_average_temperature",
      label: "BMS cell average temperature", unit: "°C"},
    CLIMIT: {kind: "diagnostics_battery_limits", field: "battery_charge_current_limit",
      label: "Battery charge current limit", unit: "A",
      note: "Documented pack limit; dynamic BMS authority is not established."},
    DLIMIT: {kind: "diagnostics_battery_limits",
      field: "battery_discharge_current_limit",
      label: "Battery discharge current limit", unit: "A",
      note: "Documented pack limit; dynamic BMS authority is not established."},
  },
  diag_internal: {
    LEAK: {kind: "diagnostics_internal", field: "leakage_current",
      label: "Leakage current", unit: "mA"},
    BAL: {kind: "diagnostics_internal", field: "bus_balance_current",
      label: "DC bus balance current", unit: "A"},
    IDC_R: {kind: "diagnostics_internal", field: "dc_current_r",
      label: "DC current R", unit: "mA"},
    IDC_S: {kind: "diagnostics_internal", field: "dc_current_s",
      label: "DC current S", unit: "mA"},
    IDC_T: {kind: "diagnostics_internal", field: "dc_current_t",
      label: "DC current T", unit: "mA"},
    UDC_R: {kind: "diagnostics_internal", field: "dc_voltage_r",
      label: "DC voltage R", unit: "mV"},
    UDC_S: {kind: "diagnostics_internal", field: "dc_voltage_s",
      label: "DC voltage S", unit: "mV"},
    UDC_T: {kind: "diagnostics_internal", field: "dc_voltage_t",
      label: "DC voltage T", unit: "mV"},
    BUSP: {kind: "diagnostics_internal", field: "bus_voltage_positive",
      label: "DC bus positive half", unit: "V"},
    BUSN: {kind: "diagnostics_internal", field: "bus_voltage_negative",
      label: "DC bus negative half", unit: "V"},
    LLC: {kind: "diagnostics_internal", field: "bus_voltage_llc",
      label: "DC bus LLC stage", unit: "V"},
    IBUCK: {kind: "diagnostics_internal", field: "buck_boost_current",
      label: "Buck/boost current", unit: "A"},
  },
  diag_system: {
    T_AMB: {kind: "diagnostics_system", field: "ambient_temperature_1",
      label: "Ambient temperature", unit: "°C"},
    T_HS: {kind: "diagnostics_system", field: "heatsink_temperature_1",
      label: "Heatsink temperature", unit: "°C"},
    T_MOD: {kind: "diagnostics_system", field: "module_temperature_1",
      label: "Module temperature", unit: "°C"},
    INSUL: {kind: "diagnostics_system", field: "insulation_resistance",
      label: "Insulation resistance", unit: "kΩ"},
    COUNTDOWN: {kind: "diagnostics_system", field: "grid_connection_countdown",
      label: "Grid connection countdown", unit: "s"},
  },
  counters: {
    PV_TODAY: {kind: "diagnostics_energy", field: "pv_energy_today",
      label: "PV energy today", unit: "kWh", counter: true},
    PV_TOTAL: {kind: "diagnostics_energy", field: "pv_energy_total",
      label: "PV energy lifetime", unit: "kWh", counter: true},
    LOAD_TODAY: {kind: "diagnostics_energy", field: "load_energy_today",
      label: "Load energy today", unit: "kWh", counter: true},
    LOAD_TOTAL: {kind: "diagnostics_energy", field: "load_energy_total",
      label: "Load energy lifetime", unit: "kWh", counter: true},
    PURCHASE_TODAY: {kind: "diagnostics_energy", field: "grid_purchase_daily",
      label: "Grid purchase today", unit: "kWh", counter: true},
    PURCHASE_TOTAL: {kind: "diagnostics_energy", field: "grid_purchase_total",
      label: "Grid purchase lifetime", unit: "kWh", counter: true},
    FEEDIN_TODAY: {kind: "diagnostics_energy", field: "grid_feed_in_daily",
      label: "Grid feed-in today", unit: "kWh", counter: true},
    FEEDIN_TOTAL: {kind: "diagnostics_energy", field: "grid_feed_in_total",
      label: "Grid feed-in lifetime", unit: "kWh", counter: true},
    CHG_TODAY: {kind: "diagnostics_energy", field: "battery_charge_daily",
      label: "Battery charge today", unit: "kWh", counter: true},
    CHG_TOTAL: {kind: "diagnostics_energy", field: "battery_charge_total_lifetime",
      label: "Battery charge lifetime", unit: "kWh", counter: true},
    DIS_TODAY: {kind: "diagnostics_energy", field: "battery_discharge_daily",
      label: "Battery discharge today", unit: "kWh", counter: true},
    DIS_TOTAL: {kind: "diagnostics_energy", field: "battery_discharge_total_lifetime",
      label: "Battery discharge lifetime", unit: "kWh", counter: true},
  },
});
export const PERSISTENT_FIELD_LABELS = Object.freeze({
  SOC: "SOC · inverter vs BMS",
  DSOC: "Δ SOC · BMS − inverter",
  U: "Voltage · inverter vs BMS",
  I: "Current · inverter vs BMS",
  P: "Power · inverter vs BMS candidate",
  TEMP: "Temperature · inverter vs BMS",
  SOH: "SOH · inverter vs BMS",
  CAP: "BMS capacity · firmware-scaled, unit unresolved",
  ECHG: "Locally integrated charge",
  EDIS: "Locally integrated discharge",
  ENET: "Locally integrated net",
});

// Persistent Omarchy history is read from the ARI local recorder only. Inverter
// battery values are the inverter battery interface (0x0604/6); BMS values are
// the unverified BMS pack telemetry block (0x900E/8). No BMS power register is
// recorded, so the BMS power overlay is an explicitly marked V×I candidate.
// Integrated energy is the recorder's own integration, separate from device
// energy counters in the "counters" group.
export const PERSISTENT_FIELDS = Object.freeze({
  SOC: [
    {phase: "total", channel: "battery1_soc", label: "Inverter SOC",
      unit: "%", boundary: "Inverter battery interface 0x0604/6",
      kind: "inverter"},
    {phase: "l2", channel: "bms_soc", label: "BMS SOC", unit: "%",
      dashed: true, marker: "square", kind: "bms",
      boundary: "Shared local-acquisition BMS pack telemetry 0x900E/8 · firmware-specific scaling verified from raw words; raw evidence preserved"},
  ],
  DSOC: [
    {phase: "l3", channel: "derived_soc_difference",
      label: "BMS − inverter SOC", unit: "pp", marker: "diamond",
      derived: true, dependencies: ["battery1_soc", "bms_soc"],
      boundary: "Calculated only from paired same-snapshot inverter and BMS SOC; definitions not calibrated"},
  ],
  U: [
    {phase: "total", channel: "battery1_voltage", label: "Inverter voltage",
      unit: "V", boundary: "Inverter battery interface 0x0604/6",
      kind: "inverter"},
    {phase: "l2", channel: "bms_total_voltage", label: "BMS voltage",
      unit: "V", dashed: true, marker: "square", kind: "bms",
      boundary: "BMS pack total voltage 0x900F · firmware scale ×0.1 V (both builds); raw word preserved"},
  ],
  I: [
    {phase: "total", channel: "battery1_current", label: "Inverter current",
      unit: "A", boundary: "Inverter battery interface 0x0605/1; charge positive",
      kind: "inverter"},
    {phase: "l2", channel: "bms_total_current", label: "BMS current",
      unit: "A", dashed: true, marker: "square", kind: "bms",
      boundary: "BMS pack current 0x9010/1 · firmware-specific scale verified (V120005 ×0.1 A, V112351 ×0.01 A); sign and measurement point unresolved; raw word preserved"},
  ],
  P: [
    {phase: "total", channel: "battery1_power", label: "Inverter power",
      unit: "W", boundary: "Inverter battery interface 0x0606/1; charge positive",
      kind: "inverter"},
    {phase: "l2", channel: "derived_bms_power_candidate",
      label: "BMS V×I candidate", unit: "W", dashed: true,
      marker: "square", derived: true,
      dependencies: ["bms_total_voltage", "bms_total_current"],
      boundary: "Display candidate from firmware-scaled BMS voltage and current; BMS current sign/measurement point unresolved; not a BMS power measurement"},
  ],
  TEMP: [
    {phase: "total", channel: "battery1_temperature", label: "Inverter temperature",
      unit: "°C", boundary: "Inverter battery interface temperature 0x0607/1",
      kind: "inverter"},
    {phase: "l2", channel: "bms_cell_average_temperature",
      label: "BMS cell avg. temperature", unit: "°C", dashed: true,
      marker: "square", kind: "bms",
      boundary: "BMS cell average temperature 0x9011/1 · firmware-specific scale verified (V120005 ×0.1 °C, V112351 ×1 °C); raw word preserved"},
  ],
  SOH: [
    {phase: "total", channel: "battery1_soh", label: "Inverter SOH",
      unit: "%", boundary: "Inverter battery interface 0x0609/1",
      kind: "inverter"},
    {phase: "l2", channel: "bms_soh", label: "BMS SOH", unit: "%",
      dashed: true, marker: "square", kind: "bms",
      boundary: "BMS pack realtime SOH 0x9013/1 · raw %; same scale on both builds"},
  ],
  CAP: [
    {phase: "l2", channel: "bms_realtime_capacity",
      label: "BMS capacity (firmware-scaled, unit unresolved)", unit: "raw",
      marker: "square", kind: "bms",
      boundary: "BMS realtime capacity 0x900E/1 · V112351 ×0.1 from preserved raw word; capacity unit (0.1% vs 0.1Ah) unresolved; never implied %"},
  ],
  ECHG: [
    {phase: "total", channel: "integrated_battery_charge_wh",
      label: "Locally integrated charge", unit: "Wh",
      derived: true, kind: "integrated_energy",
      boundary: "Locally integrated from inverter battery power samples; not a device energy counter"},
  ],
  EDIS: [
    {phase: "total", channel: "integrated_battery_discharge_wh",
      label: "Locally integrated discharge", unit: "Wh",
      derived: true, kind: "integrated_energy",
      boundary: "Locally integrated from inverter battery power samples; not a device energy counter"},
  ],
  ENET: [
    {phase: "total", channel: "integrated_battery_net_wh",
      label: "Locally integrated net", unit: "Wh",
      derived: true, kind: "integrated_energy",
      boundary: "Locally integrated net battery power; not a device energy counter"},
  ],
});

export function isPersistentHistoryGroup(group) {
  return group === "omarchy";
}
export function persistentSeries(field) {
  return (PERSISTENT_FIELDS[field] || []).map(item => ({...item}));
}
export function persistentLocalChannels(field) {
  const channels = new Set();
  for (const series of PERSISTENT_FIELDS[field] || []) {
    for (const channel of series.dependencies || [series.channel]) {
      if (!channel.startsWith("derived_")) channels.add(channel);
    }
  }
  return [...channels];
}

export function isDiagnosticGroup(group) {
  return Boolean(DIAGNOSTIC_FIELDS[group]);
}
export function diagnosticField(group, field) {
  return DIAGNOSTIC_FIELDS[group]?.[field] || null;
}
export function isCounterGroup(group) {
  return group === "counters";
}
export function channelFor(group, location, field, phase) {
  if (isDiagnosticGroup(group)) {
    const spec = diagnosticField(group, field);
    return phase === "total" && spec ? `${spec.kind}:${spec.field}` : null;
  }
  if (group === "ac") {
    if (field === "f") return location === "inverter" && phase === "total" ? "ac_frequency" : null;
    if (location === "pcc") {
      if (field === "U") return phase === "total" ? null : `pcc_voltage_estimated_${phase}`;
      if (field === "S") return phase === "total" ?
        "pcc_apparent_power_total_reported" : `pcc_apparent_power_${phase}`;
      if (field === "I") return phase === "total" ? null : `${location}_current_${phase}`;
      if (field === "P") return phase === "total" ? "pcc_active_power_total" : `${location}_active_power_${phase}`;
      if (field === "Q") return phase === "total" ? "pcc_reactive_power_total" : `${location}_reactive_power_${phase}`;
      if (field === "Q_EST") return phase === "total" ? null :
        `pcc_estimated_reactive_power_${phase}`;
      if (field === "N") return phase === "total" ? null :
        `pcc_non_active_power_${phase}`;
      if (field === "PF") return phase === "total" ? null :
        `pcc_calculated_pf_${phase}`;
    }
    if (field === "U") return phase === "total" ? null : `ac_voltage_${phase}`;
    if (field === "I") return phase === "total" ? null : `${location}_current_${phase}`;
    if (field === "S") return phase === "total" ? "inverter_apparent_power_total_reported" : `inverter_apparent_power_${phase}`;
    if (field === "N") return location === "inverter" && phase !== "total" ?
      `inverter_non_active_power_${phase}` : null;
    if (field === "Q_EST") return location === "inverter" && phase !== "total" ?
      `inverter_estimated_reactive_power_${phase}` : null;
    if (field === "PF") {
      if (phase === "total") return location === "inverter" ? "power_factor_total_reported" : null;
      return `inverter_calculated_pf_${phase}`;
    }
    return `${location}_${field === "P" ? "active" : "reactive"}_power_${phase}`;
  }
  if (group === "pv") {
    if (phase === "total") return field === "P" ? "pv_interface_combined_power" : null;
    if (phase === "l3") return null;
    return `pv${phase === "l1" ? "1" : "2"}_${{P: "power", U: "voltage", I: "current"}[field]}`;
  }
  if (group === "battery") {
    if (phase !== "total") return null;
    return `battery1_${{P: "power", U: "voltage", I: "current",
      SOC: "soc", SOH: "soh", TEMP: "temperature"}[field]}`;
  }
  if (group === "load") {
    if (field !== "P") return null;
    return phase === "total" ? "load_active_power_total" :
      `load_active_power_${phase}`;
  }
  if (group === "internal") {
    if (phase !== "total") return null;
    return field === "STATE" ? "inverter_operating_state" :
      field === "BUS" ? "dc_bus_voltage" : null;
  }
  return null;
}
const CALCULATED_CHANNELS = new Set([
  "pv_interface_combined_power",
  ...["l1", "l2", "l3"].flatMap(phase => [
    `inverter_apparent_power_${phase}`,
    `inverter_non_active_power_${phase}`,
    `inverter_calculated_pf_${phase}`,
    `inverter_estimated_reactive_power_${phase}`,
    `pcc_voltage_estimated_${phase}`,
    `pcc_apparent_power_${phase}`,
    `pcc_calculated_pf_${phase}`,
    `pcc_non_active_power_${phase}`,
    `pcc_estimated_reactive_power_${phase}`,
  ]),
]);
const ESTIMATED_CHANNELS = new Set(["l1", "l2", "l3"].flatMap(phase => [
  `inverter_estimated_reactive_power_${phase}`,
  `pcc_voltage_estimated_${phase}`,
  `pcc_apparent_power_${phase}`,
  `pcc_calculated_pf_${phase}`,
  `pcc_non_active_power_${phase}`,
  `pcc_estimated_reactive_power_${phase}`,
]));
export function isCalculatedHistoryChannel(channel) {
  return CALCULATED_CHANNELS.has(channel);
}
export function isEstimatedHistoryChannel(channel) {
  return ESTIMATED_CHANNELS.has(channel);
}
export function seriesFor(group, location, field, available) {
  if (isPersistentHistoryGroup(group)) return persistentSeries(field);
  if (isDiagnosticGroup(group)) {
    const spec = diagnosticField(group, field);
    if (!spec) return [];
    return [{phase: "total", channel: `${spec.kind}:${spec.field}`,
      field, kind: spec.kind, spec}];
  }
  return PHASES
    .map(phase => {
      let channel = channelFor(group, location, field, phase);
      // A direct reported PCC phase voltage takes precedence over the
      // experimental proxy whenever that measured channel exists.
      if (group === "ac" && location === "pcc" && field === "U" &&
          phase !== "total" && available.has(`pcc_voltage_${phase}`))
        channel = `pcc_voltage_${phase}`;
      return {phase, channel};
    })
    .filter(({ phase, channel }) => {
      if (!channel) return false;
      if (available.has(channel)) return true;

      const hasU = available.has(`ac_voltage_${phase}`);
      const hasI = available.has(`inverter_current_${phase}`);
      const hasP = available.has(`inverter_active_power_${phase}`);
      const hasPccI = available.has(`pcc_current_${phase}`);
      const hasPccP = available.has(`pcc_active_power_${phase}`);
      const hasDirectPccU = available.has(`pcc_voltage_${phase}`);
      const hasState = available.has("inverter_operating_state");
      const pccVoltageApplicable = hasDirectPccU || (hasU && hasState);

      if (channel === `inverter_apparent_power_${phase}`)
        return hasU && hasI;

      if (channel === `inverter_calculated_pf_${phase}` ||
          channel === `inverter_non_active_power_${phase}` ||
          channel === `inverter_estimated_reactive_power_${phase}`)
        return hasU && hasI && hasP;

      if (channel === `pcc_voltage_estimated_${phase}`)
        return hasU && hasState;

      if (channel === `pcc_apparent_power_${phase}`)
        return pccVoltageApplicable && hasPccI;

      if (channel === `pcc_calculated_pf_${phase}` ||
          channel === `pcc_non_active_power_${phase}` ||
          channel === `pcc_estimated_reactive_power_${phase}`)
        return pccVoltageApplicable && hasPccI && hasPccP;

      if (channel === "pv_interface_combined_power")
        return available.has("pv1_power") &&
               available.has("pv2_power");

      return false;
    });
}
