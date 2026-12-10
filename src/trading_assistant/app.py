"""Terminal menu for the trading assistant.

The menu is deliberately thin: it reads a choice, calls core logic, and prints
the result. Input and output functions are injected so the menu can be tested
without a terminal, and so a different UI (for example Streamlit) can reuse the
same core modules later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from trading_assistant import __version__
from trading_assistant.config import ConfigError, DataSource, Settings, load_settings
from trading_assistant.data_provider import DataError, create_provider
from trading_assistant.logging_setup import configure_logging
from trading_assistant.scanner import ScanMetrics, ScanResult, scan_watchlist

logger = logging.getLogger(__name__)

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]

BANNER = f"""\
==============================================================
  TRADING ASSISTANT v{__version__}  |  PAPER TRADING ONLY
  Educational research tool. Not financial advice.
=============================================================="""

QUIT_KEY = "12"


@dataclass(frozen=True)
class MenuItem:
    """One menu entry and the stage that implements it."""

    key: str
    label: str
    planned_stage: str
    needs_broker: bool = False


MENU_ITEMS: tuple[MenuItem, ...] = (
    MenuItem("1", "Scan Markets", "Stage 2A"),
    MenuItem("2", "View Trading Candidates", "Stage 8"),
    MenuItem("3", "Analyze Individual Stock", "Stage 8"),
    MenuItem("4", "View Technical Indicators", "Stage 3"),
    MenuItem("5", "Run Backtests", "Stage 7"),
    MenuItem("6", "Compare Strategies", "Stage 7"),
    MenuItem("7", "View Strategy Performance", "Stage 8"),
    MenuItem("8", "View Paper Trading Account", "Stage 2B", needs_broker=True),
    MenuItem("9", "Draft Paper Order", "Stage 8", needs_broker=True),
    MenuItem("10", "View Trade History", "Stage 8"),
    MenuItem("11", "Settings", "Stage 1"),
    MenuItem(QUIT_KEY, "Quit", "Stage 1"),
)

_ITEMS_BY_KEY = {item.key: item for item in MENU_ITEMS}


def render_menu() -> str:
    """Return the main menu as text."""
    lines = ["", "MAIN MENU"]
    lines += [f"  {item.key:>2}. {item.label}" for item in MENU_ITEMS]
    return "\n".join(lines)


def render_settings(settings: Settings) -> str:
    """Return a table of current settings with secrets masked."""
    summary = settings.safe_summary()
    width = max(len(name) for name in summary)
    lines = ["", "SETTINGS (read-only; edit .env to change)"]
    lines += [f"  {name:<{width}}  {value}" for name, value in summary.items()]
    return "\n".join(lines)


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    """Render a plain-text table with right-aligned columns."""
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    line = "  ".join("-" * w for w in widths)
    out = ["  ".join(h.rjust(w) for h, w in zip(headers, widths, strict=True)), line]
    out += ["  ".join(c.rjust(w) for c, w in zip(row, widths, strict=True)) for row in rows]
    return "\n".join(out)


def _metrics_row(rank: int, m: ScanMetrics) -> list[str]:
    return [
        str(rank),
        m.symbol,
        m.bar_date.isoformat(),
        f"{m.close:,.2f}",
        f"{m.pct_change:+.2f}%",
        f"{m.relative_volume:.2f}",
        f"{m.volume:,.0f}",
        f"{m.avg_volume:,.0f}",
        f"{m.avg_dollar_volume / 1e6:,.1f}M",
    ]


def render_scan_result(result: ScanResult) -> str:
    """Format a scan result for the terminal."""
    c = result.criteria
    lines = [
        "",
        f"SCAN RESULTS (source: {result.provider}, end-of-day daily bars)",
        f"Filters: price {c.min_price:g}-{c.max_price:g}, avg volume >= "
        f"{c.min_avg_volume:,.0f}, avg $ volume >= {c.min_avg_dollar_volume:,.0f}, "
        f"rel volume >= {c.min_relative_volume:g}, |change| >= {c.min_abs_pct_change:g}%, "
        f"lookback {c.lookback_days} days",
        "",
    ]
    headers = [
        "#",
        "Symbol",
        "Bar date",
        "Close",
        "Change",
        "RelVol",
        "Volume",
        "AvgVol",
        "Avg$Vol",
    ]
    if result.candidates:
        rows = [_metrics_row(i, m) for i, m in enumerate(result.candidates, start=1)]
        lines.append(f"Candidates ({len(result.candidates)}), ranked by relative volume:")
        lines.append(format_table(headers, rows))
    else:
        lines.append("No symbols passed the filters.")
    if result.rejected:
        lines.append("")
        lines.append(f"Rejected ({len(result.rejected)}):")
        lines += [f"  {m.symbol}: {'; '.join(m.rejection_reasons)}" for m in result.rejected]
    if result.errors:
        lines.append("")
        lines.append(f"Data errors ({len(result.errors)}):")
        lines += [f"  {symbol}: {reason}" for symbol, reason in result.errors.items()]
    lines.append("")
    lines.append("Passing the scan is not a trade signal. Candidates still need analysis.")
    return "\n".join(lines)


def scan_markets(settings: Settings) -> str:
    """Run a watchlist scan with default criteria and return the formatted report."""
    try:
        provider = create_provider(settings)
        symbols = list(settings.watchlist) or provider.list_symbols()
    except DataError as exc:
        return f"Scan Markets: {exc}"
    if not symbols:
        return "Scan Markets: the watchlist is empty."
    return render_scan_result(scan_watchlist(provider, symbols))


def handle_choice(choice: str, settings: Settings, output: OutputFn) -> bool:
    """Run one menu action.

    Returns:
        ``False`` when the user chose to quit, ``True`` otherwise.
    """
    item = _ITEMS_BY_KEY.get(choice.strip())
    if item is None:
        output(f"Invalid choice {choice.strip()!r}. Enter a number from 1 to {QUIT_KEY}.")
        return True
    if item.key == QUIT_KEY:
        output("Goodbye.")
        return False
    if item.key == "1":
        output(scan_markets(settings))
        return True
    if item.key == "11":
        output(render_settings(settings))
        return True
    if item.needs_broker:
        output(
            f"{item.label}: IBKR not connected. Broker features arrive in Stage 2B "
            "(paper accounts only)."
        )
        return True
    output(f"{item.label}: not implemented yet (planned for {item.planned_stage}).")
    return True


def run(settings: Settings, input_fn: InputFn = input, output: OutputFn = print) -> None:
    """Run the interactive menu loop until the user quits or input ends."""
    output(BANNER)
    if settings.data_source is DataSource.IBKR:
        output(
            "Note: DATA_SOURCE=ibkr is not available yet (Stage 2B). "
            "Use DATA_SOURCE=synthetic or csv for now."
        )
    keep_going = True
    while keep_going:
        output(render_menu())
        try:
            choice = input_fn("Select an option: ")
        except EOFError:
            output("")
            break
        keep_going = handle_choice(choice, settings, output)


def main() -> int:
    """Console entry point: ``trading-assistant`` or ``python -m trading_assistant``."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc)
        return 1
    configure_logging(settings.log_level)
    logger.info("app_start version=%s data_source=%s", __version__, settings.data_source.value)
    try:
        run(settings)
    except KeyboardInterrupt:
        print("\nInterrupted. Goodbye.")
    return 0
