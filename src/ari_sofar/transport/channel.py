"""Physical channel identity shared by registry, workers and ownership.

SOLARMAN ownership keeps its historical (address, port, serial) key.  Native
Modbus RTU is point-to-point and owns a serial device path: persistent by-id
paths and volatile /dev/ttyUSB* aliases that resolve to the same device must
map to the same canonical channel identity.
"""
from __future__ import annotations

import os


def canonical_serial_path(address: str) -> str:
    """Resolve a serial device path without opening it.

    ``os.path.realpath`` resolves symlinks (such as /dev/serial/by-id/... to
    /dev/ttyUSB0) without opening the device.  Missing devices keep their
    normalized absolute target so static validation never requires hardware.
    """
    if not isinstance(address, str) or not address.strip():
        return ""
    expanded = os.path.expanduser(address.strip())
    return os.path.normpath(os.path.realpath(expanded))


def device_channel_key(device) -> tuple:
    if getattr(device, "transport", None) == "modbus_rtu":
        return ("modbus_rtu", canonical_serial_path(
            getattr(device, "address", "")))
    return (getattr(device, "address", None), getattr(device, "port", None),
            getattr(device, "logger_serial", None))
