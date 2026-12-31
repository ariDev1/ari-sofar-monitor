"""Running application revision and read-only repository revision metadata.

The running revision comes only from the immutable deployment manifest created
by ``ari_sofar.lifecycle`` (or an explicit ``ARI_SOFAR_DEPLOYMENT_MANIFEST``).
It is never inferred from the mutable working tree. Local repository and
upstream tracking revisions are reported separately and labelled as such.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

from . import __version__
from .compatibility import (
    COMPATIBILITY_CONTRACT, COMPONENTS, VIEWER_API_CONTRACT,
    check_component_identity,
)

RUNTIME_IDENTITY_CONTRACT = "ari_sofar_runtime_identity_v1"
VIEWER_SUPPORTED_CAPABILITIES = (
    "read_only_acquisition",
    "local_acquisition_snapshot_v1",
    "local_acquisition_history_v1",
    "operator_recording_sessions_v1",
    "energy_accounting_v1",
    "interactive_control",
    "ems_controller_proxy",
    "system_log_v1",
    "evidence_export",
    "diagnostics",
)


def _process_start_time() -> str:
    """Best-effort process start UTC timestamp without exposing private paths."""
    try:
        stat = Path("/proc/self/stat").read_text(encoding="utf-8")
        # Fields after comm: index 0 is state (field 3); starttime is field 22.
        fields = stat[stat.rfind(")") + 2:].split()
        ticks = int(fields[19])
        ticks_per_second = os.sysconf("SC_CLK_TCK")
        boot_time = None
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                boot_time = int(line.split()[1])
                break
        if boot_time is not None and ticks_per_second > 0:
            return datetime.fromtimestamp(
                boot_time + ticks / ticks_per_second, timezone.utc).isoformat()
    except (OSError, ValueError, IndexError):
        pass
    return _PROCESS_STARTED_AT


_PROCESS_STARTED_AT = datetime.now(timezone.utc).isoformat()


def _component_compatibility_status(managed: bool) -> dict:
    check = check_component_identity(
        "viewer",
        {"contract": VIEWER_API_CONTRACT, "service_version": __version__},
        expected_contract=VIEWER_API_CONTRACT)
    return {
        "contract": COMPATIBILITY_CONTRACT,
        "component": "viewer",
        "api_contract_version": VIEWER_API_CONTRACT,
        "version": __version__,
        "minimum_version": check.get("minimum_version"),
        "compatible": bool(check.get("compatible")),
        "status": check.get("status"),
        "errors": list(check.get("errors") or []),
        "warnings": list(check.get("warnings") or []),
        "contracts": dict(COMPONENTS["viewer"].get("contracts") or {}),
        "identity_verification_status": (
            "managed_manifest" if managed else
            "unmanaged_revision_unverified"),
    }


def _manifest_path() -> Path | None:
    configured = os.environ.get("ARI_SOFAR_DEPLOYMENT_MANIFEST")
    if configured:
        return Path(configured).expanduser()
    # A deployment snapshot keeps release.json next to src/ and registers/.
    candidate = Path(__file__).resolve().parents[2] / "release.json"
    return candidate if candidate.is_file() else None


def running_manifest() -> dict | None:
    path = _manifest_path()
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("contract") != "ari_sofar_deployment_v1":
        return None
    data = dict(data)
    data["manifest_path"] = str(path)
    return data


def _git(root: Path, *args: str, timeout: float = 3.0) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=timeout,
            check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def repository_revision(root: str | Path | None, branch: str | None = None) -> dict:
    """Read-only local/upstream revision information for a repository root.

    The upstream value is the last fetched remote-tracking revision; no network
    operation is performed by this helper. Status/update commands report
    whether an update fetch has made a newer upstream revision available.
    """
    info = {
        "local_repository_revision": None,
        "local_repository_branch": None,
        "upstream_revision": None,
        "upstream_ref": None,
    }
    if not root:
        return info
    path = Path(root)
    if not path.is_dir():
        return info
    local = _git(path, "rev-parse", "--verify", "HEAD")
    local_branch = _git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    if local_branch is None:
        configured_branch = branch
    else:
        configured_branch = branch or local_branch
    upstream_ref = f"origin/{configured_branch}" if configured_branch else None
    upstream = (_git(path, "rev-parse", "--verify", upstream_ref)
                if upstream_ref else None)
    info.update({
        "local_repository_revision": local,
        "local_repository_branch": local_branch,
        "upstream_revision": upstream,
        "upstream_ref": upstream_ref,
    })
    return info


def application_info(*, database_schema_version=None,
                     database_identity_value=None) -> dict:
    manifest = running_manifest()
    common = {
        "identity_contract": RUNTIME_IDENTITY_CONTRACT,
        "application_version": __version__,
        "api_contract_version": VIEWER_API_CONTRACT,
        "supported_capabilities": list(VIEWER_SUPPORTED_CAPABILITIES),
        "process_start_time": _process_start_time(),
        "database_schema_version": database_schema_version,
        "database_identity": database_identity_value,
        "component_compatibility_status": _component_compatibility_status(
            manifest is not None),
    }
    if manifest is None:
        return {
            **common,
            "running_revision": None,
            "git_revision": None,
            "running_branch": None,
            "running_dirty": None,
            "deployment_id": None,
            "source_fingerprint": None,
            "running_version": None,
            "revision_source": "unmanaged",
            "local_repository_revision": None,
            "local_repository_branch": None,
            "upstream_revision": None,
            "upstream_ref": None,
            "note": ("Running process was not started from a managed deployment "
                     "snapshot; no running Git revision or deployment fingerprint "
                     "is claimed."),
        }
    source_root = manifest.get("source_root")
    repo = repository_revision(source_root, manifest.get("branch"))
    return {
        **common,
        "running_revision": manifest.get("revision"),
        "git_revision": manifest.get("revision"),
        "running_branch": manifest.get("branch"),
        "running_dirty": bool(manifest.get("dirty")),
        "deployment_id": manifest.get("deployment_id"),
        "source_fingerprint": manifest.get("source_fingerprint"),
        "running_version": manifest.get("version"),
        "revision_source": "deployment_manifest",
        **repo,
        "note": ("Running revision and source fingerprint are read from the "
                 "immutable deployment snapshot manifest. Local repository and "
                 "last-fetched upstream revisions are reported separately and may "
                 "differ while the service is running."),
    }
