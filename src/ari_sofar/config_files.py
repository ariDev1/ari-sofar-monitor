"""Safe initialization and provisioning helpers for private configuration.

The repository and installed wheel ship sanitized ``*.example.toml`` files.
This module creates missing private configuration files from those examples
without ever overwriting an existing file.  It uses only the standard library
so lifecycle and startup paths can call it before optional dependencies have
been installed.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import uuid

# Private configuration basename -> sanitized tracked/bundled example.
CONFIG_EXAMPLES: dict[str, str] = {
    "config.toml": "config.example.toml",
    "config.ems.toml": "config.ems.example.toml",
    "config.gateway.toml": "config.gateway.example.toml",
    "gateway.toml": "config.gateway.example.toml",
    "config.local-acquisition.toml": "config.local-acquisition.example.toml",
    "local-acquisition.toml": "config.local-acquisition.example.toml",
    "config.ems-controller.toml": "config.ems-controller.example.toml",
    "controller.toml": "config.ems-controller.example.toml",
    "config.ems-controller.snapshot.toml":
        "config.ems-controller.snapshot.example.toml",
    "ems-controller.snapshot.toml":
        "config.ems-controller.snapshot.example.toml",
}

# Standard private files initialized by an explicit installation step.
STANDARD_CONFIG_FILES = (
    "config.toml",
    "config.ems.toml",
    "config.gateway.toml",
    "config.local-acquisition.toml",
    "config.ems-controller.toml",
    "config.ems-controller.snapshot.toml",
)


class ConfigInitializationError(RuntimeError):
    """An operator-actionable configuration initialization failure."""


def example_for_config(path: str | Path) -> str | None:
    """Return the canonical example filename for a private config path."""
    return CONFIG_EXAMPLES.get(Path(path).name)


def _search_directories(search_dirs) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for item in search_dirs or ():
        if not item:
            continue
        candidate = Path(item).expanduser()
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            result.append(candidate)
    return result


def find_example(example_name: str, search_dirs=()) -> Path | None:
    """Find a sanitized example beside the checkout/config or in the wheel."""
    for directory in _search_directories(search_dirs):
        candidate = directory / example_name
        if candidate.is_file():
            return candidate
    # Source checkout fallback when a custom configuration directory is used.
    checkout = Path(__file__).resolve().parents[2] / example_name
    if checkout.is_file():
        return checkout
    try:
        from .resources import bundled_asset_path
    except Exception:  # pragma: no cover - defensive for stdlib-only use
        return None
    bundled = bundled_asset_path(example_name)
    return bundled if bundled is not None else None


def initialize_config_file(target: str | Path, *, example: str | None = None,
                           default_example: str | None = None,
                           search_dirs=(), missing_ok: bool = False) -> dict:
    """Create ``target`` from an example if and only if it is missing.

    Existing files (including symlinks) are never modified.  New files are
    created atomically with owner-only permissions so private paths and
    credentials are not exposed to other local users.
    """
    path = Path(target).expanduser()
    if path.exists() or path.is_symlink():
        return {"path": str(path), "created": False, "status": "existing"}
    example_name = example or example_for_config(path) or default_example
    if example_name is None:
        raise ConfigInitializationError(
            f"Cannot initialize {path}: no configuration example is known "
            "for this filename")
    search = (path.parent, *tuple(search_dirs or ()))
    source = find_example(example_name, search)
    if source is None and default_example and default_example != example_name:
        example_name = default_example
        source = find_example(example_name, search)
    if source is None:
        if missing_ok:
            return {"path": str(path), "created": False, "status": "template_missing",
                    "example": example_name}
        searched = ", ".join(str(item) for item in _search_directories(search))
        raise ConfigInitializationError(
            f"Missing configuration {path}, and template {example_name} was not "
            f"found in {searched or 'the configuration directory'}. Restore the "
            "example file or copy it manually; existing files are never overwritten.")
    content = source.read_bytes()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigInitializationError(
            f"Cannot create configuration directory {path.parent}: {exc}") from exc
    try:
        fd = os.open(str(path),
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600)
    except FileExistsError:
        return {"path": str(path), "created": False, "status": "existing"}
    except OSError as exc:
        raise ConfigInitializationError(
            f"Cannot create private configuration {path}: {exc}") from exc
    created = True
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd >= 0:
            os.close(fd)
        if created:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return {
        "path": str(path),
        "created": True,
        "status": "created",
        "example": str(source),
    }


def provision_owner_only_token(target: str | Path, *, token_text: str | None = None,
                               replace: bool = False) -> dict:
    """Create an owner-only bearer token file without exposing its value.

    A token is generated from the operating system CSPRNG unless explicit
    token text is supplied (for example copied over an authenticated SSH
    channel with ``--stdin``).  Existing files are refused unless ``replace``
    is explicitly requested.
    """
    path = Path(target).expanduser()
    if (path.exists() or path.is_symlink()) and not replace:
        raise ConfigInitializationError(
            f"Refusing to overwrite existing token file {path}; pass --replace "
            "only when intentionally rotating it.")
    value = (secrets.token_urlsafe(48) if token_text is None
             else str(token_text).strip())
    if not value or any(character.isspace() for character in value):
        raise ConfigInitializationError(
            "Token text must be a single non-empty line without whitespace")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigInitializationError(
            f"Cannot create token directory {path.parent}: {exc}") from exc
    payload = (value + "\n").encode("utf-8")
    if replace:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            # The temporary file was already created/fchmodded 0600; avoid a
            # post-rename path-based chmod that could follow a swapped symlink.
            if os.name == "posix":
                dir_fd = None
                try:
                    dir_fd = os.open(
                        path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    os.fsync(dir_fd)
                except OSError:
                    pass
                finally:
                    if dir_fd is not None:
                        try:
                            os.close(dir_fd)
                        except OSError:
                            pass
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                temporary.unlink()
            except OSError:
                pass
        return {"path": str(path), "created": False, "replaced": True,
                "status": "replaced"}
    try:
        fd = os.open(str(path),
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     0o600)
    except FileExistsError as exc:
        raise ConfigInitializationError(
            f"Refusing to overwrite existing token file {path}; pass --replace "
            "only when intentionally rotating it.") from exc
    except OSError as exc:
        raise ConfigInitializationError(
            f"Cannot create token file {path}: {exc}") from exc
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            path.unlink()
        except OSError:
            pass
        raise
    return {"path": str(path), "created": True, "replaced": False,
            "status": "created"}
