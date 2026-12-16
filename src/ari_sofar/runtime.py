"""Shared runtime construction helpers (config/catalogue/transport boundary).

This neutral module breaks the historical ``cli`` <-> ``web.application``
import cycle and is the single place that resolves a device catalogue and
constructs a transport through the transport registry.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .catalogue import load_catalogue
from .devices import resolve_config_path
from .transport.factory import build_transport
from .transport.base import RegisterTransport


def load_device_catalogue(settings: Any, device: Any, config_path: str | Path):
    """Load the assigned immutable catalogue relative to configuration first."""
    candidates = [
        resolve_config_path(config_path, Path("registers") / f"{device.catalogue}.toml"),
        Path("registers") / f"{device.catalogue}.toml",
    ]
    if settings.catalogue_path:
        candidates.extend((resolve_config_path(config_path, settings.catalogue_path),
                           Path(settings.catalogue_path)))
    catalogue = None
    for path in dict.fromkeys(candidates):
        if path.exists():
            candidate = load_catalogue(path)
            if candidate.id == device.catalogue:
                catalogue = candidate
                break
    if catalogue is None:
        raise ValueError(
            f"{device.id}: catalogue {device.catalogue!r} is missing or has "
            "a different identity")
    compatible, status = catalogue.compatibility(device.model, device.firmware)
    if not compatible:
        raise ValueError(f"{device.id}: {status}")
    return catalogue


def transport_for_device(device: Any, socket_timeout: float = 5) -> RegisterTransport:
    """Construct a read-only transport through the authoritative registry."""
    return build_transport(device, socket_timeout)
