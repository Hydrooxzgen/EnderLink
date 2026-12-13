"""Logging configuration for EnderLink."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup_logging(level: str = "INFO", log_file: str | None = None) -> logging.Logger:
    """Configure root logger for EnderLink with console and optional rotating file output."""
    numeric_level = getattr(logging, str(level).upper(), logging.INFO)
    root = logging.getLogger("enderlink")
    root.setLevel(numeric_level)
    root.propagate = False

    # Clear existing handlers when reconfiguring (e.g., tests or reloads)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(numeric_level)
    console_handler.setFormatter(formatter)
    root.addHandler(console_handler)

    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    ws_server_logger = logging.getLogger("websockets.server")
    ws_server_logger.setLevel(logging.CRITICAL)
    ws_server_logger.propagate = False

    return root


def get_quiet_ws_logger() -> logging.Logger:
    """Return a silent logger for websockets servers to suppress handshake noise."""
    ws_logger = logging.getLogger("enderlink.ws.quiet")
    ws_logger.setLevel(logging.CRITICAL)
    ws_logger.propagate = False
    if not ws_logger.handlers:
        ws_logger.addHandler(logging.NullHandler())
    return ws_logger
