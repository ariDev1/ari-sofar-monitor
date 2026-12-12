"""Battery capability derivation from equipment-reported identity, not guesses.

The inverter/BMS reports a module name and a pack layout. Nominal energy per
module comes from the manufacturer's datasheet, never from instantaneous
voltage, SOC or a site-specific installation value. A derived capacity is
labelled as a documented-candidate calculation; it is not a device-reported
nominal-capacity register.

Sources:
* SOFAR BTS 5K module datasheet: 5.12 kWh nominal energy per module,
  LiFePO4, 51.2 V module voltage.
* SOFAR G3 pack layout 0x900D: high byte parallel groups, low byte packs per
  group (2021 Modbus protocol; sofar-modbus battery_pack.py, Apache-2.0).
"""
from dataclasses import dataclass

MODULE_PROFILES = {
    "BTS 5K": {
        "nominal_kwh": 5.12,
        "chemistry": "LiFePO4",
        "nominal_module_voltage_v": 51.2,
        "source": "SOFAR BTS 5K module datasheet (5.12 kWh nominal per module)",
    },
}
_LAYOUT_SOURCE = ("SOFAR G3 0x900D pack layout: high byte parallel groups, "
                  "low byte packs per group")


@dataclass(frozen=True)
class PackLayout:
    raw: int
    parallel_groups: int
    packs_per_group: int

    @property
    def modules(self):
        return self.parallel_groups * self.packs_per_group


def decode_pack_layout(raw):
    """Return the documented layout fields, or ``None`` for an unusable word."""
    if not isinstance(raw, int) or not 0 <= raw <= 0xFFFF:
        return None
    layout = PackLayout(raw, (raw >> 8) & 0xFF, raw & 0xFF)
    # A zero field cannot describe an installed tower; do not invent a count.
    return layout if layout.parallel_groups and layout.packs_per_group else None


def online_groups(value):
    """Group numbers with a bit set in 0x9022, one-based; ``None`` if unusable.

    The independent implementation documents one bit per battery group. This
    is a bitmap, not a module count.
    """
    if not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        return None
    return [bit + 1 for bit in range(16) if (value >> bit) & 1]


def decode_served_pack(value):
    """Decode 0x9044 as the documented group/pack inquiry word.

    The high byte is the group index, the low byte the pack index, both
    zero-based in the protocol. One-based labels are presentation-only.
    """
    if not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        return None
    group = (value >> 8) & 0xFF
    pack = value & 0xFF
    return {"value": value, "group_index": group, "pack_index": pack,
            "group_number": group + 1, "pack_number": pack + 1}


def module_profile(name):
    """Match the equipment-reported module string to a documented profile."""
    if not isinstance(name, str):
        return None
    normalized = " ".join(name.split()).upper()
    for key, profile in MODULE_PROFILES.items():
        if normalized == key.upper():
            return {**profile, "module": key}
    return None


def configured_capacity_estimate(capacity_ah, rated_voltage_v):
    """Nominal energy from inverter-held Ah capacity and rated voltage.

    Both inputs are documented configuration registers (0x104F and 0x1050),
    not instantaneous measurements. The result is a documented candidate:
    it is installer/device configuration, not a BMS-reported rated energy.
    """
    try:
        amp_hours = float(capacity_ah)
        voltage = float(rated_voltage_v)
    except (TypeError, ValueError):
        return None
    if amp_hours <= 0 or voltage <= 0:
        return None
    nominal = round(amp_hours * voltage / 1000, 4)
    return {
        "nominal_kwh": nominal,
        "method": "configured_capacity_times_rated_voltage",
        "validation_status": "documented_candidate",
        "basis": "inverter-held battery configuration",
        "capacity_ah": amp_hours,
        "rated_voltage_v": voltage,
        "derivation": f"{amp_hours} Ah × {voltage} V rated = {nominal} kWh",
        "sources": ("SOFAR G3 battery configuration 0x104F (Ah) and 0x1050 "
                    "(rated voltage ×0.1 V); documented by the V1.22 workbook and "
                    "sofar-modbus settings.py BatteryConfig"),
        "limitations": ("Rated/configured energy, not usable energy and not a "
                        "BMS dynamic limit; derived from configuration registers"),
    }


def inferred_nominal_capacity(module_name, layout_raw):
    """A documented-candidate nominal energy, or ``None`` if not derivable."""
    profile = module_profile(module_name)
    layout = decode_pack_layout(layout_raw)
    if profile is None or layout is None:
        return None
    nominal = round(profile["nominal_kwh"] * layout.modules, 4)
    return {
        "nominal_kwh": nominal,
        "method": "calculated_from_module_profile",
        "validation_status": "documented_candidate",
        "module": profile["module"],
        "modules": layout.modules,
        "parallel_groups": layout.parallel_groups,
        "packs_per_group": layout.packs_per_group,
        "nominal_kwh_per_module": profile["nominal_kwh"],
        "chemistry": profile["chemistry"],
        "derivation": (f"{layout.parallel_groups} group(s) × "
                       f"{layout.packs_per_group} pack(s) × "
                       f"{profile['nominal_kwh']} kWh nominal per module"),
        "sources": (profile["source"], _LAYOUT_SOURCE,
                    "equipment-reported module name 0x9007 and layout 0x900D"),
        "limitations": ("Nominal energy, not usable energy; module profile is a "
                        "manufacturer datasheet value, not an acquired register"),
    }
