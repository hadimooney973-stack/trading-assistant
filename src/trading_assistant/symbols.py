"""Ticker symbol validation shared by configuration and data providers.

Symbols end up in file paths (CSV provider) and database records, so they are
validated against a strict allow-list pattern. This rules out path traversal such
as ``../secrets`` and keeps symbols in one canonical upper-case form.
"""

from __future__ import annotations

import re

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")


class InvalidSymbolError(ValueError):
    """Raised when a ticker symbol is malformed."""


def normalize_symbol(symbol: str) -> str:
    """Return the canonical upper-case symbol, or raise :class:`InvalidSymbolError`.

    Valid symbols are 1-10 characters: letters, digits, ``.`` and ``-`` (for
    share classes such as ``BRK.B``), starting with a letter or digit.
    """
    candidate = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(candidate):
        raise InvalidSymbolError(f"invalid ticker symbol {symbol!r}")
    return candidate


def parse_symbol_list(text: str) -> tuple[str, ...]:
    """Parse a comma- or whitespace-separated symbol list, de-duplicated in order."""
    seen: dict[str, None] = {}
    for token in re.split(r"[,\s]+", text):
        if token:
            seen.setdefault(normalize_symbol(token), None)
    return tuple(seen)
