"""Locate tracked register catalogues and examples in installed wheels.

Repository checkouts resolve these assets next to the configuration directory or
working tree as before. Wheel installs install the same files under
``<sysconfig data>/share/ari-sofar-monitor`` via ``pyproject.toml`` data-files;
this module provides the read-only fallback used only when a relative asset is
absent next to the configuration/working tree.
"""
from __future__ import annotations

from pathlib import Path
import sysconfig


def shared_asset_root() -> Path:
    """Return the installed share directory for non-package repository assets."""
    return Path(sysconfig.get_path("data")) / "share" / "ari-sofar-monitor"


def bundled_asset_path(relative: str | Path) -> Path | None:
    """Return an existing wheel-installed asset path, or None."""
    path = Path(relative)
    if path.is_absolute():
        return path if path.is_file() else None
    candidate = shared_asset_root() / path
    return candidate if candidate.is_file() else None

