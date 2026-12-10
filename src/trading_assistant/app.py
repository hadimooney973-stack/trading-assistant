"""Terminal menu for the trading assistant.

The menu is deliberately thin: it reads a choice, calls core logic, and prints
the result. Input and output functions are injected so the menu can be tested
without a terminal, and so a different UI (for example Streamlit) can reuse the
same core modules later.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from trading_assistant import __version__
from trading_assistant.config import ConfigError, DataSource, Settings, load_settings
from trading_assistant.data_provider import (
    BarSize,
    DataError,
    MarketDataProvider,
    create_provider,
)
from trading_assistant.indicators import compute_indicators, relative_volume_time_of_day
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


def format_table(
    headers: list[str], rows: list[list[str]], left: frozenset[int] = frozenset()
) -> str:
    """Render a plain-text table. Columns are right-aligned unless listed in ``left``."""
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]

    def render(cells: list[str]) -> str:
        parts = [
            cell.ljust(width) if i in left else cell.rjust(width)
            for i, (cell, width) in enumerate(zip(cells, widths, strict=True))
        ]
        return "  ".join(parts).rstrip()

    out = [render(headers), "  ".join("-" * w for w in widths)]
    out += [render(row) for row in rows]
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
        lines.append(format_table(headers, rows, left=frozenset({1})))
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


def _fmt(value: object, kind: str = "price") -> str:
    """Format a number for display; NaN shows as warming up."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if not isinstance(value, int | float) or math.isnan(value):
        return "n/a (insufficient history)"
    if kind == "pct":
        return f"{value:+.2f}%"
    if kind == "volume":
        return f"{value:,.0f}"
    if kind == "ratio":
        return f"{value:.2f}x"
    if kind == "plain":
        return f"{value:.1f}"
    return f"{value:,.2f}"


def _vs(close: float, level: float) -> str:
    """Describe the close relative to a level, e.g. 'above (+1.20%)'."""
    if math.isnan(level) or level == 0:
        return ""
    diff = (close / level - 1.0) * 100.0
    side = "above" if diff > 0 else "below" if diff < 0 else "at"
    return f"close {side} ({diff:+.2f}%)"


def indicator_report(settings: Settings, symbol: str) -> str:
    """Latest daily and intraday indicator values for one symbol."""
    try:
        provider = create_provider(settings)
        daily = compute_indicators(provider.get_daily_bars(symbol))
    except DataError as exc:
        return f"View Technical Indicators: {exc}"
    last = daily.iloc[-1]
    close = float(last["close"])
    rows = [
        ["Close", _fmt(close), ""],
        ["Change (1 day)", _fmt(last["pct_change"], "pct"), ""],
        ["SMA 20", _fmt(last["sma_20"]), _vs(close, last["sma_20"])],
        ["SMA 50", _fmt(last["sma_50"]), _vs(close, last["sma_50"])],
        ["EMA 9", _fmt(last["ema_9"]), _vs(close, last["ema_9"])],
        ["EMA 21", _fmt(last["ema_21"]), _vs(close, last["ema_21"])],
        ["RSI 14", _fmt(last["rsi_14"], "plain"), "0-100; 70/30 are conventional bands"],
        ["ATR 14", _fmt(last["atr_14"]), f"{last['atr_14'] / close * 100:.2f}% of close"],
        ["Hist. volatility 20d", _fmt(last["hist_vol_20"] * 100, "plain") + "%", "annualized"],
        ["Momentum 10d", _fmt(last["momentum_10"], "pct"), ""],
        ["Volume", _fmt(last["volume"], "volume"), ""],
        ["Avg volume 20d", _fmt(last["avg_volume_20"], "volume"), "previous 20 days"],
        ["Relative volume", _fmt(last["relative_volume"], "ratio"), ""],
        ["Volume spike (>=2x)", _fmt(bool(last["volume_spike"])), ""],
        ["Resistance 20d", _fmt(last["resistance"]), _vs(close, last["resistance"])],
        ["Support 20d", _fmt(last["support"]), _vs(close, last["support"])],
        ["Last swing high", _fmt(last["swing_high"]), _vs(close, last["swing_high"])],
        ["Last swing low", _fmt(last["swing_low"]), _vs(close, last["swing_low"])],
    ]
    bar_date = pd.Timestamp(daily.index[-1]).date().isoformat()
    lines = [
        "",
        f"TECHNICAL INDICATORS: {symbol.upper()} (source: {provider.name})",
        "",
        f"Daily, as of the {bar_date} close:",
        format_table(["Indicator", "Value", "Context"], rows, left=frozenset({0, 2})),
        "",
    ]
    lines += _intraday_section(provider, symbol)
    lines.append("")
    lines.append("Values are descriptive measurements, not trade signals.")
    return "\n".join(lines)


def _intraday_section(provider: MarketDataProvider, symbol: str) -> list[str]:
    """Latest 5-minute indicator values, or a note if there is no intraday data."""
    try:
        bars = provider.get_intraday_bars(symbol, BarSize.MIN_5)
    except DataError as exc:
        return [f"Intraday (5-min): not available ({exc})."]
    intraday = compute_indicators(bars)
    intraday["rvol_tod"] = relative_volume_time_of_day(bars["volume"], sessions=5)
    last = intraday.iloc[-1]
    close = float(last["close"])
    stamp = pd.Timestamp(intraday.index[-1]).strftime("%Y-%m-%d %H:%M")
    rows = [
        ["Close", _fmt(close), ""],
        ["Session VWAP", _fmt(last["vwap"]), _vs(close, last["vwap"])],
        ["EMA 9", _fmt(last["ema_9"]), _vs(close, last["ema_9"])],
        ["RSI 14", _fmt(last["rsi_14"], "plain"), ""],
        ["ATR 14", _fmt(last["atr_14"]), ""],
        [
            "Rel. volume (time of day)",
            _fmt(last["rvol_tod"], "ratio"),
            "vs same bar, prior 5 sessions",
        ],
    ]
    return [
        f"Intraday 5-min, bar starting {stamp}:",
        format_table(["Indicator", "Value", "Context"], rows, left=frozenset({0, 2})),
    ]


def view_indicators(settings: Settings, input_fn: InputFn) -> str:
    """Ask for a symbol (default: first watchlist symbol) and report its indicators."""
    try:
        provider = create_provider(settings)
        default = (list(settings.watchlist) or provider.list_symbols() or [""])[0]
    except DataError as exc:
        return f"View Technical Indicators: {exc}"
    prompt = f"Symbol [{default}]: " if default else "Symbol: "
    try:
        symbol = input_fn(prompt).strip() or default
    except EOFError:
        return "View Technical Indicators: cancelled."

    if not symbol:
        return "View Technical Indicators: no symbol entered."
    return indicator_report(settings, symbol)


def handle_choice(
    choice: str, settings: Settings, output: OutputFn, input_fn: InputFn = input
) -> bool:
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
    if item.key == "4":
        output(view_indicators(settings, input_fn))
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
        keep_going = handle_choice(choice, settings, output, input_fn)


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
