"""Running application revision and read-only repository revision metadata.

The running revision comes only from the immutable deployment manifest created
by ``ari_sofar.lifecycle`` (or an explicit ``ARI_SOFAR_DEPLOYMENT_MANIFEST``).
It is never inferred from the mutable working tree. Local repository and
upstream tracking revisions are reported separately and labelled as such.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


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


def application_info() -> dict:
    manifest = running_manifest()
    if manifest is None:
        return {
            "running_revision": None,
            "running_branch": None,
            "running_dirty": None,
            "deployment_id": None,
            "running_version": None,
            "revision_source": "unmanaged",
            "local_repository_revision": None,
            "local_repository_branch": None,
            "upstream_revision": None,
            "upstream_ref": None,
            "note": ("Running process was not started from a managed deployment "
                     "snapshot; no running Git revision is claimed."),
        }
    source_root = manifest.get("source_root")
    repo = repository_revision(source_root, manifest.get("branch"))
    return {
        "running_revision": manifest.get("revision"),
        "running_branch": manifest.get("branch"),
        "running_dirty": bool(manifest.get("dirty")),
        "deployment_id": manifest.get("deployment_id"),
        "running_version": manifest.get("version"),
        "revision_source": "deployment_manifest",
        "running_manifest_path": manifest.get("manifest_path"),
        **repo,
        "note": ("Running revision is read from the immutable deployment snapshot "
                 "manifest. Local repository and last-fetched upstream revisions are "
                 "reported separately and may differ while the service is running."),
    }
