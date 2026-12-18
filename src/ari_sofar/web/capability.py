"""Compatibility re-export of the central capability authority.

The implementation lives in :mod:`ari_sofar.capability` so core evidence/export
modules do not depend on the web package.
"""
from ari_sofar.capability import *  # noqa: F401,F403
from ari_sofar.capability import __dict__ as _capability_dict

# Keep direct attribute imports explicit for static readers/tools.
AC_MASK_ADDRESS = _capability_dict["AC_MASK_ADDRESS"]
INTERNAL_MASK_ADDRESS = _capability_dict["INTERNAL_MASK_ADDRESS"]
DC_BUS_ADDRESS = _capability_dict["DC_BUS_ADDRESS"]
AC_MASK_WORDS = _capability_dict["AC_MASK_WORDS"]
AC_MASK_SPAN = _capability_dict["AC_MASK_SPAN"]
DIAGNOSTIC_PHASE_ACTIVE_POWER_NAMES = _capability_dict[
    "DIAGNOSTIC_PHASE_ACTIVE_POWER_NAMES"]
annotate_ac_measurements = _capability_dict["annotate_ac_measurements"]
ac_capability = _capability_dict["ac_capability"]
load_capability = _capability_dict["load_capability"]
internal_status = _capability_dict["internal_status"]
mask_value = _capability_dict["mask_value"]
