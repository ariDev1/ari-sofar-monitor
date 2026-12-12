// Independent SOFAR channel mapping; unavailable quantities are never synthesized.
export const COLORS = Object.freeze({l1: "#70d7ff", l2: "#76e2a0",
  l3: "#ffd166", total: "#ff8bd1"});
export const PHASES = ["l1", "l2", "l3", "total"];
export const FIELDS = Object.freeze({ac: ["P", "Q", "U", "I", "S", "N", "PF", "f"],
  pv: ["P", "U", "I"], battery: ["P", "U", "I", "SOC", "SOH", "TEMP"],
  internal: ["STATE", "BUS"]});
export function channelFor(group, location, field, phase) {
  if (group === "ac") {
    if (field === "f") return location === "inverter" && phase === "total" ? "ac_frequency" : null;
    if (location === "pcc") {
      if (field === "U") return null;
      if (field === "S") return phase === "total" ? "pcc_apparent_power_total_reported" : null;
      if (field === "I") return phase === "total" ? null : `${location}_current_${phase}`;
      if (field === "P") return phase === "total" ? "pcc_active_power_total" : `${location}_active_power_${phase}`;
      if (field === "Q") return phase === "total" ? "pcc_reactive_power_total" : `${location}_reactive_power_${phase}`;
      if (field === "N") return null;
      if (field === "PF") return phase === "total" ? null : `pcc_power_factor_${phase}`;
    }
    if (field === "U") return phase === "total" ? null : `ac_voltage_${phase}`;
    if (field === "I") return phase === "total" ? null : `${location}_current_${phase}`;
    if (field === "S") return phase === "total" ? "inverter_apparent_power_total_reported" : `inverter_apparent_power_${phase}`;
    if (field === "N") return location === "inverter" && phase !== "total" ?
      `inverter_non_active_power_${phase}` : null;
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
  if (group === "internal") {
    if (phase !== "total") return null;
    return field === "STATE" ? "inverter_operating_state" :
      field === "BUS" ? "dc_bus_voltage" : null;
  }
  return null;
}
export function seriesFor(group, location, field, available) {
  return PHASES
    .map(phase => ({
      phase,
      channel: channelFor(group, location, field, phase)
    }))
    .filter(({ phase, channel }) => {
      if (!channel) return false;
      if (available.has(channel)) return true;

      const hasU = available.has(`ac_voltage_${phase}`);
      const hasI = available.has(`inverter_current_${phase}`);
      const hasP = available.has(`inverter_active_power_${phase}`);

      if (channel === `inverter_apparent_power_${phase}`)
        return hasU && hasI;

      if (channel === `inverter_calculated_pf_${phase}`)
        return hasU && hasI && hasP;

      if (channel === `inverter_non_active_power_${phase}`)
        return hasU && hasI && hasP;

      if (channel === "pv_interface_combined_power")
        return available.has("pv1_power") &&
               available.has("pv2_power");

      return false;
    });
}
