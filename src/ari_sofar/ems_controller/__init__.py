"""Standalone read-only shadow ARI EMS controller.

The controller observes the inverter through the authenticated read-only
gateway/snapshot protocol and may optionally host one isolated, read-only
Emonio P3 Modbus/TCP FC03 measurement worker.  It has no serial access, no
command credential, no write transport and no dependency on the Viewer or
monitor database.
"""

from .. import __version__

CONTROLLER_CONTRACT = "ari_sofar_ems_controller_shadow_v1"
SERVICE_NAME = "ari-sofar-ems-controller"
VERSION = __version__

__all__ = ["CONTROLLER_CONTRACT", "SERVICE_NAME", "VERSION"]
