"""Import daily bars from a local, already-downloaded Stooq bulk snapshot.

There is **no network access** here: Stooq is ending its data service on
2027-01-01, so this module only *reads* a snapshot the user has downloaded and
unzipped (default ``~/stooq-data/daily``) and writes the requested symbols in
the app's CSV layout (``<SYMBOL>_1d.csv``) to a git-ignored folder (default
``data/stooq``). Daily bars only.

Snapshot format (inspected 2026-12-14):

* files: ``data/daily/us/<exchange> <stocks|etfs>/[n/]<symbol>.us.txt``
* header: ``<TICKER>,<PER>,<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<VOL>,<OPENINT>``
* ``PER`` = ``D``, ``DATE`` = ``YYYYMMDD``, ``TIME`` = ``000000``
* prices appear split- **and** dividend-adjusted (inferred from the data);
  volumes are fractional because they are adjusted too.

Guarantees:

* The snapshot is never modified (files are opened read-only).
* Only the symbols the user lists are imported.
* Prices and volumes are copied as the **original text**: no float round trip,
  no rounding. Only the date is reformatted (``20261211`` -> ``2026-12-11``).
* Data is never silently dropped or repaired: a file with any problem (bad
  header, non-daily rows, unparseable or impossible values, duplicate or
  unsorted dates) is **not imported** and is reported with its problems.
* Symbols with fewer than ``min_bars`` bars are skipped and listed with their
  bar counts.
* Existing output files are never overwritten unless ``overwrite`` is set.

Stooq data is for non-commercial use: never commit or redistribute it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from trading_assistant.data_provider import validate_bars
from trading_assistant.symbols import InvalidSymbolError, normalize_symbol

STOOQ_HEADER = "<TICKER>,<PER>,<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<VOL>,<OPENINT>"
APP_HEADER = "timestamp,open,high,low,close,volume"
METADATA_FILE = "IMPORT_METADATA.json"
WATCHLIST_FILE = "watchlist.csv"
DEFAULT_SOURCE = Path("~/stooq-data/daily")
DEFAULT_DEST = Path("data/stooq")
DEFAULT_MIN_BARS = 2_500
MAX_PROBLEMS_SHOWN = 5
CAVEAT = "static adjusted snapshot to {date}; survivorship bias; not expected performance"
SURVIVORSHIP_WARNING = (
    "The snapshot contains only symbols that were still listed in 2026 (every file's "
    "last bar is between 2026-07-01 and 2026-12-11): companies delisted earlier are "
    "missing. Together with a hand-picked watchlist, this biases backtest results upward."
)
_DATE = re.compile(r"^\d{8}$")


# --- Symbols ---------------------------------------------------------------------------


def app_symbol(raw: str) -> str:
    """Convert a Stooq or user symbol to the app's form.

    Stooq writes preferred shares with ``_`` (``fitb_k``); the app uses ``.``
    (``FITB.K``). Share classes keep ``-`` (``BIO-B``).

    Raises:
        InvalidSymbolError: If the result is not a valid app symbol.
    """
    cleaned = raw.strip()
    if cleaned.lower().endswith(".us.txt"):
        cleaned = cleaned[: -len(".us.txt")]
    elif cleaned.upper().endswith(".US"):
        cleaned = cleaned[: -len(".US")]
    return normalize_symbol(cleaned.replace("_", "."))


def parse_symbol_text(text: str) -> list[str]:
    """Symbols from text: commas, spaces or new lines; ``#`` starts a comment."""
    tokens: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0]
        tokens += [t for t in re.split(r"[,\s]+", line) if t]
    return tokens


# --- Snapshot index ----------------------------------------------------------------------


@dataclass(frozen=True)
class SourceFile:
    """One file in the snapshot."""

    path: Path
    relative: str
    category: str  # "stocks", "etfs" or "other"


def index_snapshot(source: Path) -> dict[str, list[SourceFile]]:
    """Map app symbols to their snapshot files (file names only; nothing is read)."""
    index: dict[str, list[SourceFile]] = {}
    for dirpath, _dirs, files in os.walk(source):
        folder = Path(dirpath)
        rel_folder = folder.relative_to(source)
        lowered = str(rel_folder).lower()
        category = "etfs" if "etf" in lowered else "stocks" if "stock" in lowered else "other"
        for name in files:
            if not name.lower().endswith(".us.txt"):
                continue
            try:
                symbol = app_symbol(name)
            except InvalidSymbolError:
                continue
            index.setdefault(symbol, []).append(
                SourceFile(folder / name, str(rel_folder / name), category)
            )
    return index


# --- Parsing and validation ----------------------------------------------------------------


@dataclass
class ParsedFile:
    """Rows of one snapshot file, kept as original text, plus any problems found."""

    rows: list[tuple[str, str, str, str, str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    empty: bool = False
    sha256: str = ""

    @property
    def bars(self) -> int:
        return len(self.rows)


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_stooq_file(path: Path, expected_ticker: str) -> ParsedFile:
    """Read and check one Stooq daily file without changing any value."""
    raw = path.read_bytes()
    result = ParsedFile(sha256=hashlib.sha256(raw).hexdigest())
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if not lines or not any(line.strip() for line in lines):
        result.empty = True
        return result
    if lines[0].strip() != STOOQ_HEADER:
        result.problems.append(f"unexpected header {lines[0].strip()[:60]!r}")
        return result
    previous_date = ""
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        parts = line.strip().split(",")
        where = f"line {number}"
        if len(parts) != 10:
            result.problems.append(f"{where}: expected 10 fields, found {len(parts)}")
            continue
        ticker, per, date, time, o, h, lo, c, v, _oi = parts
        if ticker.upper() != expected_ticker:
            result.problems.append(f"{where}: ticker {ticker!r} != {expected_ticker!r}")
        if per != "D":
            result.problems.append(f"{where}: not a daily bar (PER={per!r})")
        if time != "000000":
            result.problems.append(f"{where}: unexpected time {time!r} for a daily bar")
        if not _DATE.match(date):
            result.problems.append(f"{where}: bad date {date!r}")
            continue
        try:
            datetime.strptime(date, "%Y%m%d")
        except ValueError:
            result.problems.append(f"{where}: invalid date {date!r}")
            continue
        if date <= previous_date:
            result.problems.append(
                f"{where}: date {date} is not after the previous date {previous_date}"
            )
        previous_date = max(previous_date, date)
        values = [_number(x) for x in (o, h, lo, c, v)]
        if any(x is None for x in values):
            result.problems.append(f"{where}: unparseable number")
            continue
        fo, fh, fl, fc, fv = (float(x) for x in values if x is not None)
        if min(fo, fh, fl, fc) <= 0:
            result.problems.append(f"{where}: non-positive price")
        if fh < max(fo, fc) or fl > min(fo, fc) or fl > fh:
            result.problems.append(f"{where}: inconsistent OHLC (o={o} h={h} l={lo} c={c})")
        if fv < 0:
            result.problems.append(f"{where}: negative volume")
        iso = f"{date[:4]}-{date[4:6]}-{date[6:]}"
        result.rows.append((iso, o, h, lo, c, v))
    if not result.problems and result.rows:
        # Belt and braces: the app's own validator must keep every row.
        frame = pd.DataFrame(
            [[float(x) for x in row[1:]] for row in result.rows],
            columns=["open", "high", "low", "close", "volume"],
            index=pd.DatetimeIndex([row[0] for row in result.rows]),
        )
        kept = len(validate_bars(frame, source=str(path.name)))
        if kept != len(result.rows):
            result.problems.append(
                f"the app's validator would drop {len(result.rows) - kept} row(s)"
            )
    return result


def render_app_csv(parsed: ParsedFile) -> str:
    """The app's CSV layout, with prices and volumes as their original text."""
    body = "".join(f"{d},{o},{h},{lo},{c},{v}\n" for d, o, h, lo, c, v in parsed.rows)
    return APP_HEADER + "\n" + body


# --- Import ----------------------------------------------------------------------------------


@dataclass
class ImportedSymbol:
    """One imported symbol."""

    symbol: str
    bars: int
    first_date: str
    last_date: str
    category: str
    source_file: str
    sha256: str
    status: str  # "written", "overwritten" or "unchanged"


@dataclass
class ImportReport:
    """Everything the import did, and did not do, and why."""

    dest: Path
    imported: list[ImportedSymbol] = field(default_factory=list)
    skipped_short: list[tuple[str, int]] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    invalid_symbols: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)
    invalid: dict[str, list[str]] = field(default_factory=dict)
    excluded_etfs: list[str] = field(default_factory=list)
    not_overwritten: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    snapshot_date: str | None = None


def import_symbols(
    symbols: list[str],
    source: Path = DEFAULT_SOURCE,
    dest: Path = DEFAULT_DEST,
    min_bars: int = DEFAULT_MIN_BARS,
    stocks_only: bool = False,
    overwrite: bool = False,
) -> ImportReport:
    """Import the listed symbols from the snapshot into ``dest``.

    Raises:
        FileNotFoundError: If ``source`` is not a directory.
        ValueError: If no symbols are given or ``min_bars`` is negative.
    """
    source = source.expanduser()
    if not source.is_dir():
        raise FileNotFoundError(f"snapshot folder not found: {source}")
    if not symbols:
        raise ValueError("list at least one symbol to import")
    if min_bars < 0:
        raise ValueError("min_bars must be >= 0")
    report = ImportReport(dest=dest)
    wanted: dict[str, None] = {}
    for raw in symbols:
        try:
            wanted.setdefault(app_symbol(raw), None)
        except InvalidSymbolError:
            report.invalid_symbols.append(raw)
    index = index_snapshot(source)
    dest.mkdir(parents=True, exist_ok=True)

    for symbol in wanted:
        files = index.get(symbol, [])
        if not files:
            report.not_found.append(symbol)
            continue
        if stocks_only:
            files = [f for f in files if f.category != "etfs"]
            if not files:
                report.excluded_etfs.append(symbol)
                continue
        ticker = symbol.replace(".", "_") + ".US"
        parsed = [(f, parse_stooq_file(f.path, ticker)) for f in files]
        usable = [(f, p) for f, p in parsed if not p.empty and not p.problems]
        if not usable:
            if all(p.empty for _f, p in parsed):
                report.empty.append(symbol)
            else:
                report.invalid[symbol] = [
                    f"{f.relative}: {msg}" for f, p in parsed for msg in p.problems
                ][:MAX_PROBLEMS_SHOWN]
            continue
        usable.sort(key=lambda fp: (-fp[1].bars, fp[0].relative))
        chosen_file, chosen = usable[0]
        if len(files) > 1:
            others = ", ".join(
                f"{f.relative} ({p.bars:,} bars)" for f, p in parsed if f is not chosen_file
            )
            report.duplicates.append(
                f"{symbol}: kept {chosen_file.relative} ({chosen.bars:,} bars) over {others}"
            )
        if chosen.bars < min_bars:
            report.skipped_short.append((symbol, chosen.bars))
            continue
        content = render_app_csv(chosen)
        target = dest / f"{symbol}_1d.csv"
        status = "written"
        if target.exists():
            if target.read_text() == content:
                status = "unchanged"
            elif not overwrite:
                report.not_overwritten.append(symbol)
                continue
            else:
                status = "overwritten"
        if status != "unchanged":
            target.write_text(content)
        report.imported.append(
            ImportedSymbol(
                symbol=symbol,
                bars=chosen.bars,
                first_date=chosen.rows[0][0],
                last_date=chosen.rows[-1][0],
                category=chosen_file.category,
                source_file=chosen_file.relative,
                sha256=chosen.sha256,
                status=status,
            )
        )
    _write_watchlist(dest)
    report.snapshot_date = _write_metadata(dest, source, report, min_bars)
    return report


def _write_watchlist(dest: Path) -> None:
    symbols = sorted(p.name[: -len("_1d.csv")] for p in dest.glob("*_1d.csv"))
    if symbols:
        (dest / WATCHLIST_FILE).write_text("symbol\n" + "".join(f"{s}\n" for s in symbols))


def load_metadata(directory: Path) -> dict[str, Any] | None:
    """The import metadata of a CSV folder, or ``None`` if it has none."""
    path = Path(directory) / METADATA_FILE
    if not path.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return data


def _write_metadata(dest: Path, source: Path, report: ImportReport, min_bars: int) -> str | None:
    existing = load_metadata(dest) or {}
    symbols: dict[str, Any] = dict(existing.get("symbols", {}))
    for item in report.imported:
        symbols[item.symbol] = {
            "bars": item.bars,
            "first_date": item.first_date,
            "last_date": item.last_date,
            "category": item.category,
            "source_file": item.source_file,
            "source_sha256": item.sha256,
        }
    # Keep only symbols whose files exist in the folder.
    symbols = {s: v for s, v in symbols.items() if (dest / f"{s}_1d.csv").is_file()}
    snapshot_date = max((v["last_date"] for v in symbols.values()), default=None)
    metadata = {
        "source": "Stooq bulk historical daily data (US), imported from a local copy",
        "source_folder": str(source),
        "network_access": "none",
        "license_note": (
            "Stooq data is provided for non-commercial use. Do not commit, publish or "
            "redistribute it."
        ),
        "snapshot_date": snapshot_date,
        "bar_size": "1d",
        "price_adjustment": (
            "split- and dividend-adjusted (inferred from the data, not documented by the "
            "source); old prices will not match historical quotes"
        ),
        "volume_note": "volumes are fractional because they are adjusted as well",
        "survivorship_warning": SURVIVORSHIP_WARNING,
        "caveat": CAVEAT.format(date=snapshot_date) if snapshot_date else None,
        "append_warning": (
            "Do not append new bars to these files: the snapshot is static and adjusted, "
            "and new raw bars would not share its adjustment."
        ),
        "imported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "min_bars": min_bars,
        "symbols": dict(sorted(symbols.items())),
    }
    (dest / METADATA_FILE).write_text(json.dumps(metadata, indent=2) + "\n")
    return snapshot_date


def snapshot_caveat(directory: Path) -> str | None:
    """The one-line caveat for a folder imported from the snapshot, if any."""
    metadata = load_metadata(directory)
    if not metadata or not metadata.get("snapshot_date"):
        return None
    return CAVEAT.format(date=metadata["snapshot_date"])


# --- Command line ------------------------------------------------------------------------------


def render_report(report: ImportReport, min_bars: int) -> str:
    """Human-readable import summary."""
    lines = [f"Imported {len(report.imported)} symbol(s) into {report.dest}:"]
    for item in report.imported:
        lines.append(
            f"  {item.symbol:<10} {item.bars:>7,} bars  {item.first_date} .. {item.last_date}"
            f"  {item.category:<6}  ({item.status})"
        )
    if report.skipped_short:
        lines.append(f"Skipped: fewer than {min_bars:,} daily bars (lower with --min-bars):")
        lines += [f"  {s:<10} {n:>7,} bars" for s, n in report.skipped_short]
    sections = [
        ("Not found in the snapshot", report.not_found),
        ("Invalid symbol names", report.invalid_symbols),
        ("Empty files (nothing to import)", report.empty),
        ("ETFs excluded (--stocks-only)", report.excluded_etfs),
        ("Not overwritten: file exists and differs (use --overwrite)", report.not_overwritten),
        ("Duplicates resolved (kept the longer history)", report.duplicates),
    ]
    for title, items in sections:
        if items:
            lines.append(f"{title}:")
            lines += [f"  {item}" for item in items]
    if report.invalid:
        lines.append("Invalid data (NOT imported; nothing was repaired or dropped):")
        for symbol, problems in report.invalid.items():
            lines += [f"  {symbol}: {p}" for p in problems]
    if report.snapshot_date:
        lines += [
            "",
            f"Metadata written to {report.dest / METADATA_FILE}.",
            "Caveat: " + CAVEAT.format(date=report.snapshot_date) + ".",
            "Prices appear split- and dividend-adjusted: old prices will not match "
            "historical quotes. Do not append new bars to these files.",
            f"Use it: DATA_SOURCE=csv CSV_DATA_DIR={report.dest} python -m trading_assistant",
        ]
    lines.append(
        "Stooq data is for non-commercial use: never commit or redistribute it. The default "
        f"folder {DEFAULT_DEST} is git-ignored; a custom --dest must be outside Git or ignored."
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """``python scripts/import_stooq.py --symbols AAPL,MSFT [...]``."""
    parser = argparse.ArgumentParser(
        description="Import DAILY bars for listed symbols from a local Stooq snapshot "
        "(read-only, no network)."
    )
    parser.add_argument("--symbols", default="", help="comma-separated symbols, e.g. AAPL,MSFT")
    parser.add_argument("--symbols-file", type=Path, help="text file of symbols (# comments)")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    parser.add_argument("--min-bars", type=int, default=DEFAULT_MIN_BARS)
    parser.add_argument("--stocks-only", action="store_true", help="skip ETFs")
    parser.add_argument("--overwrite", action="store_true", help="replace differing files")
    args = parser.parse_args(argv)

    symbols = parse_symbol_text(args.symbols.replace(",", "\n"))
    if args.symbols_file is not None:
        try:
            symbols += parse_symbol_text(args.symbols_file.read_text())
        except OSError as exc:
            print(f"Cannot read --symbols-file: {exc.strerror}")
            return 2
    if not symbols:
        print("List the symbols to import with --symbols and/or --symbols-file.")
        return 2
    try:
        report = import_symbols(
            symbols,
            source=args.source,
            dest=args.dest,
            min_bars=args.min_bars,
            stocks_only=args.stocks_only,
            overwrite=args.overwrite,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Import failed: {exc}")
        return 2
    print(render_report(report, args.min_bars))
    return 0
