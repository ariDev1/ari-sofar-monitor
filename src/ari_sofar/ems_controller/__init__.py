"""Standalone read-only shadow ARI EMS controller.

This package can only observe through the authenticated FC03 gateway read
protocol.  It has no serial access, no command credential, no write transport
and no dependency on the Viewer, monitor database or Emonio.
"""

from .. import __version__

CONTROLLER_CONTRACT = "ari_sofar_ems_controller_shadow_v1"
SERVICE_NAME = "ari-sofar-ems-controller"
VERSION = __version__

__all__ = ["CONTROLLER_CONTRACT", "SERVICE_NAME", "VERSION"]
