"""Reviewed production inverter device identities.

The identifiers are configuration keys for the two production installations;
a catalogue/command entry still requires explicit per-device configuration,
authorization and capability evidence and never grants authority by itself.
"""
from __future__ import annotations

ARI_DEVICE_ID = "inverter_home"
LABOR_DEVICE_ID = "inverter_lab"
PRODUCTION_DEVICE_IDS = frozenset({ARI_DEVICE_ID, LABOR_DEVICE_ID})
