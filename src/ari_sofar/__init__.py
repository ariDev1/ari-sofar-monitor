"""ARI SOFAR Monitor measurement and acquisition package."""

from importlib.metadata import PackageNotFoundError, version as _package_version

# pyproject.toml is the single authoritative version source. The fallback is
# deliberately not a release number so a source tree without installation
# cannot claim a version it does not have.
try:
    __version__ = _package_version("ari-sofar-monitor")
except PackageNotFoundError:  # pragma: no cover - only outside an installed env
    __version__ = "0.0.0+unknown"
