"""ARI SOFAR Monitor measurement and acquisition package."""

from importlib.metadata import PackageNotFoundError, version as _package_version
from pathlib import Path

# pyproject.toml is the single authoritative version source. A source tree
# reads it directly, so a version bump cannot be masked by stale installed
# metadata; an installed wheel falls back to its distribution metadata.
def _version():
    try:
        document = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if document.is_file():
            import tomllib
            return tomllib.loads(document.read_text())["project"]["version"]
    except (OSError, KeyError, ValueError):
        pass
    try:
        return _package_version("ari-sofar-monitor")
    except PackageNotFoundError:  # pragma: no cover - outside an installed env
        return "0.0.0+unknown"


__version__ = _version()
