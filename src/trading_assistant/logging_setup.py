"""Structured logging configuration.

Log lines use a ``key=value`` layout so they are easy to grep and parse. Callers
write an event name followed by key=value pairs, for example
``logger.info("ibkr_connected host=%s port=%s", host, port)``. Secrets must never
be passed to a logger; configuration holds them as ``SecretStr``.
"""

from __future__ import annotations

import logging

_FORMAT = "ts=%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s"


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once, with a structured single-line format."""
    logging.basicConfig(level=level, format=_FORMAT, force=True)
