"""Structured logging configuration.

Log lines use a ``key=value`` layout so they are easy to grep and parse. Callers
write an event name followed by key=value pairs, for example
``logger.info("scan_complete provider=%s symbols=%d", name, count)``. Secrets must never
be passed to a logger; configuration holds them as ``SecretStr``.

Full logs go to a file (``LOG_FILE``, git-ignored); only warnings and errors
reach the terminal, so log lines do not interleave with the menu.
"""

from __future__ import annotations

import logging
from pathlib import Path

_FORMAT = "ts=%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s"


def configure_logging(level: str = "INFO", log_file: Path | None = None) -> None:
    """Configure root logging once: file at ``level``, terminal at WARNING."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(level)
    formatter = logging.Formatter(_FORMAT)
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(formatter)
    root.addHandler(console)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
