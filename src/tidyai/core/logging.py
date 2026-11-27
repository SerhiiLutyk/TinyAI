"""Logging configuration built on loguru.

A rotating file log is written to ``%APPDATA%/TidyAI/logs`` and (in debug
builds) to the console.  Log records must never contain API keys, file
contents, or the full prompt payload; call sites are expected to log hashes and
counts instead.  :func:`redact` is a last line of defence for values that may
sneak into a message.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

import psutil
from loguru import logger

from tidyai.core import paths

_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|token|secret|authorization)\s*[=:]\s*\S+"),
    re.compile(r"\b(AIza|sk-|sk-ant-|gsk_)[A-Za-z0-9_\-]{8,}"),
)

_CONFIGURED = False


def redact(text: str) -> str:
    """Remove common secret shapes from a log line."""
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def setup_logging(*, debug: bool = False, log_directory: Path | None = None) -> Path:
    """Configure loguru once and return the active log file path."""
    global _CONFIGURED
    target_dir = log_directory or paths.log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / "tidyai.log"

    if _CONFIGURED:
        return log_path

    logger.remove()
    # A windowed (PyInstaller) build has no console: ``sys.stderr`` is ``None``.
    if sys.stderr is not None:
        logger.add(
            sys.stderr,
            level="DEBUG" if debug else "INFO",
            colorize=True,
            format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
            backtrace=debug,
        )
    logger.add(
        log_path,
        level="DEBUG" if debug else "INFO",
        rotation="5 MB",
        retention=5,
        compression="zip",
        enqueue=True,
        encoding="utf-8",
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{line} - {message}",
    )

    class _InterceptHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                level: Any = logger.level(record.levelname).name
            except ValueError:  # pragma: no cover - exotic level names
                level = record.levelno
            frame: Any = logging.currentframe()
            depth = 2
            while frame and frame.f_code.co_filename == logging.__file__:
                frame = frame.f_back
                depth += 1
            logger.opt(depth=depth, exception=record.exc_info).log(
                level, redact(record.getMessage())
            )

    logging.basicConfig(handlers=[_InterceptHandler()], level=logging.INFO, force=True)
    _CONFIGURED = True
    logger.debug("Logging initialised -> {}", log_path)
    return log_path


def reset_logging() -> None:
    """Test helper: forget the configured state."""
    global _CONFIGURED
    _CONFIGURED = False


def log_own_memory(label: str) -> None:
    """Record what this process occupies; used by the smoke test."""
    info = psutil.Process().memory_info()
    private = getattr(info, "private", info.vms)
    logger.info(
        "{} memory: working set {:.1f} MB, private {:.1f} MB",
        label,
        info.rss / 1024**2,
        private / 1024**2,
    )
