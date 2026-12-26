"""Structured, redacted operational logging.

The application records measurement truth in SQLite; these logs are operational
diagnostics only and never replace evidence.  Credentials, logger/inverter
serials, raw register words and unrestricted free-form payloads are never
written by the helpers in this module.
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
from typing import Any

from .private_fs import ensure_private_parent, secure_private_file

LOGGER_NAME = "ari_sofar"


class _SafeStreamHandler(logging.StreamHandler):
    """Stream handler that tolerates a captured/closed test stream at teardown."""

    def emit(self, record):
        try:
            if self.stream is None or getattr(self.stream, "closed", False):
                self.stream = sys.stderr
            if getattr(self.stream, "closed", False):
                return
            super().emit(record)
        except (ValueError, OSError):
            # Logging must never break acquisition or test teardown.
            pass
_SENSITIVE_KEY = re.compile(
    r"(?i)(password|passwd|token|secret|serial|credential|authorization|raw_words)")
_BEARER = re.compile(r"(?i)(authorization\s*[:=]\s*)([^\r\n]+)")
_BASIC = re.compile(r"(?i)(basic\s+)[A-Za-z0-9+/=]+")
_SERIAL = re.compile(r"(?i)(logger[_ ]?serial|inverter[_ ]?serial)(\s*[:=]\s*)(\S+)")
_DEFAULT_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def redact_text(value: Any) -> str:
    """Remove common credential/serial shapes from an arbitrary log message."""
    text = str(value)
    lower = text.lower()
    if "authorization" in lower:
        text = _BEARER.sub(r"\1[redacted]", text)
    if "basic" in lower:
        text = _BASIC.sub(r"\1[redacted]", text)
    if "serial" in lower:
        text = _SERIAL.sub(r"\1\2[redacted]", text)
    return text


def structured_message(event: str, **context: Any) -> str:
    """Format a stable event plus allow-listed scalar context fields."""
    parts = [f"event={event}"]
    for key in sorted(context):
        if _SENSITIVE_KEY.search(key):
            continue
        value = context[key]
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            rendered = redact_text(value).replace("\n", " ").replace("\r", " ")
            if " " in rendered or "=" in rendered:
                rendered = repr(rendered)
            parts.append(f"{key}={rendered}")
    return " ".join(parts)


def log_event(logger: logging.Logger, level: int, event: str, **context: Any) -> None:
    logger.log(level, structured_message(event, **context))


def configure_logging(*, level: str | int | None = None,
                      log_file: str | os.PathLike[str] | None = None,
                      force: bool = False) -> logging.Logger:
    """Configure the local logger once.

    By default no file is created.  Set ``ARI_SOFAR_LOG_FILE`` (or pass
    ``log_file``) to write a private 0600 rotating local log.  ``force`` is
    intended for tests to reconfigure handlers explicitly.
    """
    logger = logging.getLogger(LOGGER_NAME)
    level_value = level if level is not None else os.environ.get(
        "ARI_SOFAR_LOG_LEVEL", "INFO")
    if isinstance(level_value, str):
        level_value = getattr(logging, level_value.upper(), logging.INFO)
    logger.setLevel(level_value)
    if logger.handlers and not force:
        return logger
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass
    logger.propagate = False
    destination = log_file if log_file is not None else os.environ.get(
        "ARI_SOFAR_LOG_FILE")
    formatter = logging.Formatter(_DEFAULT_FORMAT)
    if destination:
        path = Path(destination).expanduser()
        ensure_private_parent(path)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                         0o600)
            os.close(fd)
            secure_private_file(path, 0o600)
        except OSError:
            pass
        class _PrivateRotatingFileHandler(RotatingFileHandler):
            def _open(self):
                stream = super()._open()
                secure_private_file(self.baseFilename, 0o600)
                return stream

            def doRollover(self):
                super().doRollover()
                secure_private_file(self.baseFilename, 0o600)

        handler: logging.Handler = _PrivateRotatingFileHandler(
            path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        secure_private_file(path, 0o600)
    else:
        handler = _SafeStreamHandler()
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    return logger


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    return logging.getLogger(name)
