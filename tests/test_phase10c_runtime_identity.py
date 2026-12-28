"""Phase 10C permanent runtime identity and diagnostics-surface regressions."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

import pytest

from ari_sofar import __version__
from ari_sofar.compatibility import VIEWER_API_CONTRACT
from ari_sofar.revision import (
    RUNTIME_IDENTITY_CONTRACT, VIEWER_SUPPORTED_CAPABILITIES,
    application_info,
)
from nav_helpers import open_drawer
from test_workspace_browser import open_viewer, workspace_service  # noqa: F401


def _parse_iso(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def test_runtime_identity_unmanaged_never_claims_revision_or_private_path(
        monkeypatch):
    monkeypatch.delenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", raising=False)
    info = application_info()
    assert info["identity_contract"] == RUNTIME_IDENTITY_CONTRACT
    assert info["application_version"] == __version__
    assert info["api_contract_version"] == VIEWER_API_CONTRACT
    assert info["supported_capabilities"] == list(
        VIEWER_SUPPORTED_CAPABILITIES)
    assert "read_only_acquisition" in info["supported_capabilities"]
    assert "energy_accounting_v1" in info["supported_capabilities"]
    parsed = _parse_iso(info["process_start_time"])
    assert parsed.tzinfo is not None
    assert parsed.timestamp() > 0
    assert info["running_revision"] is None
    assert info["git_revision"] is None
    assert info["deployment_id"] is None
    assert info["source_fingerprint"] is None
    assert info["revision_source"] == "unmanaged"
    compatibility = info["component_compatibility_status"]
    assert compatibility["contract"]
    assert compatibility["component"] == "viewer"
    assert compatibility["api_contract_version"] == VIEWER_API_CONTRACT
    assert compatibility["version"] == __version__
    assert compatibility["compatible"] is True
    assert compatibility["status"] == "compatible"
    assert compatibility["identity_verification_status"] == \
        "unmanaged_revision_unverified"
    assert "running_manifest_path" not in info
    raw = json.dumps(info)
    assert "manifest_path" not in raw
    assert "token" not in raw.lower()
    assert "secret" not in raw.lower()


def test_runtime_identity_managed_reports_fingerprint_and_compatibility(
        tmp_path, monkeypatch):
    manifest = {
        "contract": "ari_sofar_deployment_v1",
        "deployment_id": "synthetic-runtime-identity-1",
        "version": "0.11.0",
        "revision": "c" * 40,
        "branch": "synthetic-branch",
        "dirty": False,
        "source_root": str(tmp_path),
        "source_fingerprint": "d" * 64,
        "schema_version": 9,
        "private_note": "must not be exposed",
    }
    path = tmp_path / "release.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", str(path))
    info = application_info()
    assert info["running_revision"] == "c" * 40
    assert info["git_revision"] == "c" * 40
    assert info["deployment_id"] == "synthetic-runtime-identity-1"
    assert info["source_fingerprint"] == "d" * 64
    assert info["running_version"] == "0.11.0"
    assert info["application_version"] == __version__
    assert info["revision_source"] == "deployment_manifest"
    assert info["component_compatibility_status"][
        "identity_verification_status"] == "managed_manifest"
    assert info["component_compatibility_status"]["compatible"] is True
    parsed = _parse_iso(info["process_start_time"])
    assert parsed.tzinfo is not None
    raw = json.dumps(info)
    assert str(path) not in raw
    assert str(tmp_path) not in raw
    assert "private_note" not in raw
    assert "must not be exposed" not in raw


def test_diagnostics_interface_exposes_runtime_identity_fields(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        try:
            open_viewer(page, workspace_service)
            open_drawer(page, "diagnostics")
            page.locator("#diagnostics-body").get_by_text(
                "Application version", exact=False).wait_for(timeout=10000)
            text = page.locator("#diagnostics-body").inner_text()
            lowered = text.lower()
            for label in ("application version", "git revision",
                          "deployment id", "source fingerprint",
                          "api contract version", "supported capabilities",
                          "process start time",
                          "component compatibility status"):
                assert label in lowered, label
            assert __version__ in text
            assert VIEWER_API_CONTRACT in text
            assert "read_only_acquisition" in text
            assert "compatible" in lowered
        finally:
            page.close()
            browser.close()
