"""Shared gateway credential-file handling (owner-only token files)."""
from __future__ import annotations

import hmac
import os
from pathlib import Path


class TokenFileError(Exception):
    def __init__(self, message: str, *, permission_error: bool = False):
        super().__init__(message)
        self.permission_error = permission_error


def load_owner_only_token(token_file: str | Path) -> str:
    """Load a non-empty bearer token from an owner-only credential file."""
    if not isinstance(token_file, (str, Path)) or not str(token_file).strip():
        raise TokenFileError("Gateway token_file path is required")
    path = Path(os.path.expandvars(str(token_file))).expanduser()
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise TokenFileError(
            f"Gateway credential file does not exist: {path}") from exc
    except PermissionError as exc:
        raise TokenFileError(
            f"Permission denied reading gateway credential file: {path}",
            permission_error=True) from exc
    except OSError as exc:
        raise TokenFileError(
            f"Cannot inspect gateway credential file: {exc}") from exc
    if info.st_mode & 0o077:
        raise TokenFileError(
            "Gateway credential file permissions are too open; restrict to owner "
            "only (for example chmod 600)")
    try:
        token = path.read_text(encoding="utf-8").strip()
    except PermissionError as exc:
        raise TokenFileError(
            f"Permission denied reading gateway credential file: {path}",
            permission_error=True) from exc
    except OSError as exc:
        raise TokenFileError(
            f"Cannot read gateway credential file: {exc}") from exc
    if not token:
        raise TokenFileError("Gateway credential file is empty")
    return token


def token_matches(provided: str | None, expected: str | None) -> bool:
    """Constant-time comparison safe for arbitrary Unicode header values."""
    if not isinstance(provided, str) or not isinstance(expected, str):
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
