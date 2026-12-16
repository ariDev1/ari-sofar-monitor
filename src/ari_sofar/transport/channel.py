"""Physical channel identity shared by registry, workers and ownership.

SOLARMAN ownership keeps its historical (address, port, serial) key.  Native
Modbus RTU is point-to-point and owns a serial device path: persistent by-id
paths and volatile /dev/ttyUSB* aliases that resolve to the same device must
map to the same canonical channel identity.  Remote RTU channels are keyed by
their gateway endpoint and gateway-configured serial channel identity.
"""
from __future__ import annotations

import ipaddress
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


def is_loopback_host(host: str) -> bool:
    """Return True for localhost / loopback IP literals (no DNS lookup)."""
    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def interface_channel_key(interface) -> tuple | None:
    transport = getattr(interface, "transport", None)
    if transport == "modbus_rtu":
        return ("modbus_rtu", canonical_serial_path(
            getattr(interface, "address", "")))
    if transport == "remote_rtu":
        address = str(getattr(interface, "address", "")).strip().lower()
        port = getattr(interface, "port", None)
        channel = str(getattr(interface, "gateway_channel", "")).strip()
        return ("remote_rtu", address, port, channel)
    return (getattr(interface, "address", None), getattr(interface, "port", None),
            getattr(interface, "logger_serial", None))


def device_channel_key(device) -> tuple | None:
    """Canonical channel key for the selected active interface, if any."""
    interfaces = getattr(device, "interfaces", ())
    if interfaces:
        active = getattr(device, "active_interface", None)
        if active in (None, "none"):
            return None
        selected = next((item for item in interfaces if item.id == active), None)
        if selected is None:
            return None
        return interface_channel_key(selected)
    if getattr(device, "active_interface", None) == "none":
        return None
    return interface_channel_key(device)
