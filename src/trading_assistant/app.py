"""Terminal menu for the trading assistant.

The menu is deliberately thin: it reads a choice, calls core logic, and prints
the result. Input and output functions are injected so the menu can be tested
without a terminal, and so a different UI (for example Streamlit) can reuse the
same core modules later.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import pandas as pd

from trading_assistant import __version__
from trading_assistant.backtesting import (
    BacktestConfig,
    BacktestMetrics,
    BacktestResult,
    compare_strategies,
    detect_all,
    run_backtest,
    strategies_for,
)
from trading_assistant.candidates import (
    CandidateConfig,
    CandidateReport,
    SymbolAnalysis,
    analyze_symbol,
    find_candidates,
    result_key,
    strategy_history,
)
from trading_assistant.claude_analyst import ClaudeAnalysis, ClaudeAnalyst, build_payload
from trading_assistant.config import ConfigError, DataSource, RiskSettings, Settings, load_settings
from trading_assistant.data_provider import (
    BarSize,
    DataError,
    MarketDataProvider,
    create_provider,
)
from trading_assistant.indicators import compute_indicators, relative_volume_time_of_day
from trading_assistant.logging_setup import configure_logging
from trading_assistant.orders import (
    Broker,
    EntryType,
    OrderManager,
    OrderSafetyError,
)
from trading_assistant.patterns import PatternName, detect_patterns
from trading_assistant.research import (
    DEFAULT_GRIDS,
    ExperimentReport,
    chronological_split,
    combined_sessions,
    parameter_experiment,
    run_period,
)
from trading_assistant.risk_management import (
    AccountState,
    TradeProposal,
    TradeRiskAssessment,
    assess_trade,
    portfolio_exposure,
)
from trading_assistant.scanner import ScanMetrics, ScanResult, scan_watchlist
from trading_assistant.scoring import ScoredCandidate
from trading_assistant.sim_broker import SimulatedBroker
from trading_assistant.stooq_import import snapshot_caveat
from trading_assistant.storage import Storage
from trading_assistant.visualization import (
    plot_equity_curve,
    plot_price_chart,
    plot_strategy_comparison,
)

logger = logging.getLogger(__name__)

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]

BANNER = f"""\
==============================================================
  TRADING ASSISTANT v{__version__}  |  SIMULATED TRADING ONLY
  Educational research tool. Not financial advice.
=============================================================="""

QUIT_KEY = "12"


@dataclass(frozen=True)
class MenuItem:
    """One menu entry and the stage that implements it."""

    key: str
    label: str
    planned_stage: str


MENU_ITEMS: tuple[MenuItem, ...] = (
    MenuItem("1", "Scan Markets", "Stage 2A"),
    MenuItem("2", "View Trading Candidates", "Stage 4"),
    MenuItem("3", "Analyze Individual Stock", "Stage 4"),
    MenuItem("4", "View Technical Indicators", "Stage 3"),
    MenuItem("5", "Run Backtests", "Stage 7"),
    MenuItem("6", "Compare Strategies", "Stage 7"),
    MenuItem("7", "View Strategy Performance", "Stage 8"),
    MenuItem("8", "View Simulated Paper Account", "Stage 2B"),
    MenuItem("9", "Draft Paper Order (simulated)", "Stage 2B"),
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


def render_settings(settings: Settings, orders_on: bool | None = None) -> str:
    """Return a table of current settings with secrets masked."""
    summary = settings.safe_summary()
    if orders_on is not None:
        summary["Simulated order entry (now)"] = "ENABLED" if orders_on else "disabled"
    width = max(len(name) for name in summary)
    lines = ["", "SETTINGS (edit .env to change; simulated order entry can be toggled here)"]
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


_T = TypeVar("_T")


def make_storage(settings: Settings) -> Storage:
    """Open the SQLite database (tests may replace this)."""
    return Storage(settings.database_path)


def make_broker(settings: Settings, storage: Storage) -> Broker | None:
    """The in-program simulated broker: the only broker this application has.

    Returns ``None`` if market data cannot be loaded. Tests may replace this.
    """
    try:
        provider = create_provider(settings)
    except DataError:
        return None
    return SimulatedBroker(provider, storage, settings.risk.account_equity)


def orders_enabled(settings: Settings, storage: Storage) -> bool:
    """Effective simulated-order switch: Settings override, else PAPER_ORDERS_ENABLED."""
    stored = storage.sim_get_state("orders_enabled")
    return settings.paper.orders_enabled if stored is None else stored == "true"


@contextmanager
def _simulation(settings: Settings) -> Iterator[tuple[Storage, Broker | None]]:
    """Open the database and the simulated broker for one menu action."""
    storage = make_storage(settings)
    try:
        yield storage, make_broker(settings, storage)
    finally:
        storage.close()


def _reference_symbol(settings: Settings, broker: SimulatedBroker) -> str | None:
    try:
        symbols = list(settings.watchlist) or broker.provider.list_symbols()
    except DataError:
        return None
    return symbols[0] if symbols else None


def _evaluate(settings: Settings, storage: Storage, broker: Broker | None) -> list[str]:
    """Advance the simulation to the latest data and sync stored order statuses."""
    lines: list[str] = []
    if isinstance(broker, SimulatedBroker):
        report = broker.advance(_reference_symbol(settings, broker))
        lines.append(report.line())
        lines += [f"  - {event}" for event in report.events]
    if broker is not None and broker.is_simulated():
        OrderManager(
            broker, orders_enabled(settings, storage), settings.risk, storage
        ).sync_open_orders()
    return lines


def account_state(settings: Settings) -> AccountState:
    """The simulated account's state for risk sizing (flat if unavailable)."""
    try:
        with _simulation(settings) as (_storage, broker):
            if broker is not None and broker.is_simulated():
                return broker.account_snapshot().to_account_state()
    except (sqlite3.Error, OSError, DataError) as exc:
        logger.warning("account_state_unavailable reason=%s", type(exc).__name__)
    return AccountState.flat(settings.risk)


def _chart_line(make: Callable[[], Path]) -> str:
    """Create a chart; a plotting problem is logged and never breaks the menu."""
    try:
        return f"\nChart saved: {make()}"
    except (ValueError, OSError, KeyError) as exc:
        logger.warning("chart_failed reason=%s", exc)
        return "\nChart could not be created (see the log file)."


def data_caveat(settings: Settings) -> str | None:
    """Caveat for data imported from the static snapshot (``None`` otherwise)."""
    if settings.data_source is not DataSource.CSV:
        return None
    return snapshot_caveat(settings.csv_data_dir)


def _caveat_line(caveat: str | None) -> list[str]:
    return [f"Data: {caveat}."] if caveat else []


def _caveat(settings: Settings) -> str:
    """Short caveat printed on charts."""
    if settings.data_source is DataSource.SYNTHETIC:
        return "Synthetic data"
    return data_caveat(settings) or ""


def _safe_save(settings: Settings, action: Callable[[Storage], _T]) -> _T | None:
    """Run a storage action; a database problem is logged, never fatal to the menu."""
    try:
        storage = make_storage(settings)
        try:
            return action(storage)
        finally:
            storage.close()
    except (sqlite3.Error, OSError) as exc:
        logger.warning("storage_failed reason=%s", type(exc).__name__)
        return None


def scan_markets(settings: Settings) -> str:
    """Run a watchlist scan with default criteria and return the formatted report."""
    try:
        provider = create_provider(settings)
        symbols = list(settings.watchlist) or provider.list_symbols()
    except DataError as exc:
        return f"Scan Markets: {exc}"
    if not symbols:
        return "Scan Markets: the watchlist is empty."
    result = scan_watchlist(provider, symbols)
    scan_id = _safe_save(settings, lambda st: st.save_scan(result))
    saved = f"\nSaved as scan #{scan_id}." if scan_id else ""
    return render_scan_result(result) + saved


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
    report = indicator_report(settings, symbol)
    if report.startswith("View Technical Indicators:"):
        return report

    def chart() -> Path:
        provider = create_provider(settings)
        return plot_price_chart(
            provider.get_daily_bars(symbol),
            symbol.upper(),
            BarSize.DAY_1,
            settings.output_dir,
            caveat=_caveat(settings),
        )

    return report + _chart_line(chart)


_PATTERN_LABELS = {
    "breakout": "Breakout",
    "bull_flag": "Bull flag",
    "opening_range_breakout": "Opening range brk",
    "ma_crossover": "MA crossover",
    "volume_spike": "Volume spike",
    "vwap_reclaim": "VWAP reclaim",
}


def _signal_time(candidate: ScoredCandidate) -> str:
    ts = pd.Timestamp(candidate.pattern.detected_at)
    if candidate.pattern.timeframe is BarSize.DAY_1:
        return ts.strftime("%Y-%m-%d")
    return ts.strftime("%m-%d %H:%M")


ACCOUNT_NOTE = (
    "Sizing uses the SIMULATED paper account (menu 8): its open positions and today's P&L\n"
    "count against the risk limits."
)


def _assess(
    candidate: ScoredCandidate, limits: RiskSettings, account: AccountState | None = None
) -> TradeRiskAssessment:
    return assess_trade(
        TradeProposal.from_pattern(candidate.pattern),
        account or AccountState.flat(limits),
        limits,
    )


def render_risk(r: TradeRiskAssessment, indent: str = "    ") -> list[str]:
    """Every risk calculation for one trade, for display before any order."""
    eq_note = "of equity"
    status = "APPROVED" if r.approved else "REJECTED"
    lines = [
        f"{indent}Risk ({status}): {r.sized_quantity:,} shares, binding cap "
        f"{r.binding_constraint} (caps: "
        + ", ".join(f"{k} {v:,}" for k, v in r.size_caps.items())
        + ")",
        f"{indent}  Position value {r.position_value:,.2f} ({r.position_pct_of_equity:.2f}% "
        f"{eq_note}) | risk/share {r.risk_per_share:,.2f} | risk budget {r.risk_budget:,.2f}",
        f"{indent}  Max loss at stop {r.potential_loss:,.2f} "
        f"({r.potential_loss_pct_of_equity:.2f}% {eq_note}) | potential profit at target "
        f"{r.potential_profit:,.2f} | R/R {r.risk_reward:.2f} | daily-loss room "
        f"{r.remaining_daily_loss:,.2f}",
    ]
    lines += [f"{indent}  [{'ok' if c.passed else 'FAIL'}] {c.name}: {c.detail}" for c in r.checks]
    return lines


def _candidate_row(
    candidate: ScoredCandidate,
    age: int | None,
    limits: RiskSettings,
    account: AccountState | None = None,
) -> list[str]:
    p = candidate.pattern
    risk = _assess(candidate, limits, account)
    return [
        str(candidate.rank or ""),
        p.symbol,
        _PATTERN_LABELS.get(p.pattern.value, p.pattern.value),
        p.timeframe.value,
        _signal_time(candidate),
        "" if age is None else str(age),
        f"{p.entry:,.2f}",
        f"{p.stop_loss:,.2f}",
        f"{p.target:,.2f}",
        f"{candidate.effective_risk_reward:.2f}",
        f"{risk.quantity:,}" if risk.approved else "rej",
        f"{candidate.total_score:.1f}",
    ]


CANDIDATE_HEADERS = [
    "#",
    "Symbol",
    "Pattern",
    "TF",
    "Signal bar",
    "Ago",
    "Entry",
    "Stop",
    "Target",
    "EffR/R",
    "Qty",
    "Score",
]
_CANDIDATE_FOOTER = (
    "Ago = bars before the latest bar. EffR/R = reward/risk with the target capped at the\n"
    "nearest overhead resistance (a scoring input); the risk check uses the planned 2R target.\n"
    "Score = weighted 0-100 heuristic (not a probability); the backtest-history component\n"
    "is past, in-sample performance.\n"
    "Qty = shares allowed by the risk limits (rej = rejected; menu 3 shows why).\n"
    + ACCOUNT_NOTE
    + "\nNothing here is a recommendation to trade."
)


def render_candidates(
    report: CandidateReport,
    limits: RiskSettings | None = None,
    account: AccountState | None = None,
) -> str:
    """Format ranked candidates for the terminal."""
    eligible = len(report.scan.candidates)
    total = eligible + len(report.scan.rejected) + len(report.scan.errors)
    lines = [
        "",
        f"TRADING CANDIDATES (source: {report.scan.provider}; "
        f"{eligible}/{total} symbols passed the liquidity scan)",
        "",
    ]
    limits = limits or RiskSettings()
    if report.candidates:
        rows = [
            _candidate_row(c, report.bars_ago.get(result_key(c.pattern)), limits, account)
            for c in report.candidates
        ]
        lines.append(format_table(CANDIDATE_HEADERS, rows, left=frozenset({1, 2})))
    else:
        lines.append("No recent setups on the eligible symbols.")
    for symbol, notes in report.notes.items():
        lines += [f"Note ({symbol}): {note}" for note in notes]
    lines += ["", _CANDIDATE_FOOTER]
    return "\n".join(lines)


def make_analyst(settings: Settings) -> ClaudeAnalyst:
    """Create the Claude analyst (tests replace this to inject a fake client)."""
    return ClaudeAnalyst(settings.anthropic)


def _bullets(title: str, items: list[str]) -> list[str]:
    return [f"    {title}:"] + [f"      - {item}" for item in items] if items else []


def render_claude_analysis(
    analysis: ClaudeAnalysis, candidates: tuple[ScoredCandidate, ...] | list[ScoredCandidate]
) -> str:
    """Format Claude's analysis, clearly separated from the quantitative results."""
    lines = ["", "CLAUDE ANALYSIS (subjective, advisory only; Python levels and scores are final)"]
    if analysis.status == "unavailable":
        lines.append(f"Not available: {'; '.join(analysis.issues)}")
        return "\n".join(lines)
    if analysis.status == "rejected" or analysis.response is None:
        lines.append(
            f"Rejected after {analysis.attempts} attempts: the response failed validation "
            "or the numeric cross-check, so it is not shown. Issues:"
        )
        lines += [f"  - {issue}" for issue in analysis.issues[:5]]
        if len(analysis.issues) > 5:
            lines.append(f"  ... and {len(analysis.issues) - 5} more")
        return "\n".join(lines)
    lines.append(
        f"Verified: schema-valid, and every number was cross-checked against the Python data "
        f"(model {analysis.model}, attempt {analysis.attempts})."
    )
    lines += ["", f"Overview: {analysis.response.overview}"]
    for i, c in enumerate(candidates[: len(analysis.response.assessments)], start=1):
        a = analysis.assessment_for(f"C{i}")
        if a is None:
            continue
        p = c.pattern
        lines += [
            "",
            f"[C{i}] {p.symbol} {_PATTERN_LABELS.get(p.pattern.value, p.pattern.value)} "
            f"({p.timeframe.value}): Python rank {c.rank}, score {c.total_score:.1f} | "
            f"Claude's subjective rank {a.claude_rank}, confidence {a.confidence} "
            "(not used in any calculation)",
            f"    {a.summary}",
        ]
        lines += _bullets("Strengths", a.strengths)
        lines += _bullets("Weaknesses", a.weaknesses)
        lines += _bullets("Risks", a.risks)
        lines += _bullets("Conflicting signals", a.conflicting_signals)
        lines += _bullets("Why it may be unsuitable", a.unsuitable_reasons)
    if analysis.response.data_limitations:
        lines += ["", "Data limitations:"]
        lines += [f"  - {item}" for item in analysis.response.data_limitations]
    return "\n".join(lines)


def _ask_claude(
    settings: Settings,
    candidates: tuple[ScoredCandidate, ...] | list[ScoredCandidate],
    bars_ago: dict[str, int],
    provider: MarketDataProvider,
    input_fn: InputFn,
    scan_id: int | None = None,
) -> str:
    """Offer a Claude review of the top candidates; it costs API credits, so default No."""
    if not candidates:
        return ""
    analyst = make_analyst(settings)
    if not analyst.available:
        return (
            "\nClaude analysis: set ANTHROPIC_MODEL (and ANTHROPIC_API_KEY, or run "
            "`ant auth login`) in .env to enable it."
        )
    top = list(candidates)[:5]
    try:
        answer = input_fn(f"Ask Claude to explain and critique the top {len(top)}? [y/N]: ")
    except EOFError:
        return ""
    if answer.strip().lower() not in {"y", "yes"}:
        return ""
    payload = build_payload(
        top, data_source=settings.data_source.value, bars_ago=bars_ago, provider=provider
    )
    analysis = analyst.analyze(payload)
    _safe_save(settings, lambda st: st.save_claude_analysis(analysis, scan_id))
    return render_claude_analysis(analysis, top)


def view_candidates(
    settings: Settings, input_fn: InputFn | None = None, output: OutputFn | None = None
) -> str:
    """Run the candidate pipeline over the watchlist, optionally with Claude's review.

    With ``output``, the table is emitted immediately (before the Claude prompt)
    and only the Claude section is returned.
    """
    try:
        provider = create_provider(settings)
        symbols = list(settings.watchlist) or provider.list_symbols()
    except DataError as exc:
        return f"View Trading Candidates: {exc}"
    if not symbols:
        return "View Trading Candidates: the watchlist is empty."
    report = find_candidates(provider, symbols)
    saved = _safe_save(settings, lambda st: st.save_candidate_report(report))
    scan_id = saved[0] if saved else None
    text = render_candidates(report, settings.risk, account_state(settings))
    if saved:
        text += (
            f"\nSaved as scan #{saved[0]} with {len(saved[1])} candidates (menu 9 drafts orders)."
        )
    if input_fn is None:
        return text
    if output is not None:
        output(text)
        text = ""
    return text + _ask_claude(
        settings, report.candidates, report.bars_ago, provider, input_fn, scan_id
    )


def render_analysis(
    analysis: SymbolAnalysis,
    config: CandidateConfig,
    limits: RiskSettings | None = None,
    account: AccountState | None = None,
) -> str:
    """Format every recent setup for one symbol with its full score breakdown."""
    close = f"{analysis.last_daily_close:,.2f}" if analysis.last_daily_close is not None else "n/a"
    limits = limits or RiskSettings()
    lines = ["", f"ANALYSIS: {analysis.symbol} (last daily close {close})"]
    lines += [f"Note: {note}" for note in analysis.notes]
    if not analysis.scored:
        lines += [
            "",
            f"No setups on the last {config.daily_recent_bars} daily bars or the last "
            f"{config.intraday_recent_bars} intraday bars.",
        ]
    for c in analysis.scored:
        p = c.pattern
        age = analysis.bars_ago.get(result_key(p))
        lines += [
            "",
            f"[{c.rank}] {_PATTERN_LABELS.get(p.pattern.value, p.pattern.value)} "
            f"({p.timeframe.value}, signal bar {_signal_time(c)}, "
            f"{age} bar{'' if age == 1 else 's'} ago)  "
            f"score {c.total_score:.1f}/100",
            f"    Entry {p.entry:,.2f} | Stop {p.stop_loss:,.2f} | Target {p.target:,.2f} | "
            f"R/R {p.risk_reward:.2f} (effective {c.effective_risk_reward:.2f})",
            "    Evidence:",
        ]
        lines += [f"      - {line}" for line in p.evidence]
        lines += render_risk(_assess(c, limits, account))
        rows = [
            [
                comp.name,
                "-" if comp.raw_value is None else f"{comp.raw_value:.3g}",
                "-" if comp.score is None else f"{comp.score:.0f}",
                f"{comp.weight:g}",
                comp.explanation,
            ]
            for comp in c.components
        ]
        table = format_table(
            ["Component", "Raw", "Score", "Weight", "Explanation"], rows, left=frozenset({0, 4})
        )
        lines += ["    " + line for line in table.splitlines()]
    lines += [
        "",
        ACCOUNT_NOTE,
        "Scores rank setups by transparent rules; they are not probabilities or advice.",
    ]
    return "\n".join(lines)


def analyze_stock(settings: Settings, input_fn: InputFn, output: OutputFn | None = None) -> str:
    """Ask for a symbol and show its recent setups with score breakdowns."""
    try:
        provider = create_provider(settings)
        default = (list(settings.watchlist) or provider.list_symbols() or [""])[0]
    except DataError as exc:
        return f"Analyze Individual Stock: {exc}"
    try:
        symbol = input_fn(f"Symbol [{default}]: " if default else "Symbol: ").strip() or default
    except EOFError:
        return "Analyze Individual Stock: cancelled."
    if not symbol:
        return "Analyze Individual Stock: no symbol entered."
    config = CandidateConfig()
    try:
        history = strategy_history(provider, list(settings.watchlist) or provider.list_symbols())
        analysis = analyze_symbol(provider, symbol, config, historical=history)
    except DataError as exc:
        return f"Analyze Individual Stock: {exc}"
    _safe_save(
        settings, lambda st: st.save_candidates(analysis.scored, f"analysis:{analysis.symbol}")
    )
    text = render_analysis(analysis, config, settings.risk, account_state(settings))

    def chart() -> Path:
        daily = provider.get_daily_bars(analysis.symbol)
        all_daily = detect_patterns(daily, analysis.symbol, BarSize.DAY_1)
        shown = [p for p in all_daily if pd.Timestamp(p.detected_at) >= daily.index[-160]]
        top_daily = next(
            (c.pattern for c in analysis.scored if c.pattern.timeframe is BarSize.DAY_1), None
        )
        return plot_price_chart(
            daily,
            analysis.symbol,
            BarSize.DAY_1,
            settings.output_dir,
            patterns=shown,
            levels=top_daily,
            caveat=_caveat(settings),
        )

    text += _chart_line(chart)
    if output is not None:
        output(text)  # show the breakdown before asking about Claude
        text = ""
    return text + _ask_claude(
        settings, analysis.scored, dict(analysis.bars_ago), provider, input_fn
    )


BACKTEST_DISCLAIMER = (
    "Past results on this data do not predict future returns. Synthetic or small samples\n"
    "say nothing about real markets; see docs/backtesting.md for limitations."
)


def _num(value: float | None, fmt: str = "{:.2f}") -> str:
    return "n/a" if value is None else fmt.format(value)


def _ask(input_fn: InputFn, prompt: str, default: str) -> str | None:
    try:
        return input_fn(f"{prompt} [{default}]: ").strip() or default
    except EOFError:
        return None


def _choose_timeframe(input_fn: InputFn) -> BarSize | None:
    answer = _ask(input_fn, "Timeframe (1d or 5min)", "1d")
    if answer is None:
        return None
    try:
        timeframe = BarSize(answer.lower())
    except ValueError:
        return None
    return timeframe if timeframe in (BarSize.DAY_1, BarSize.MIN_5) else None


def _choose_strategy(input_fn: InputFn, timeframe: BarSize) -> PatternName | None:
    options = strategies_for(timeframe)
    listing = ", ".join(f"{i}={s.value}" for i, s in enumerate(options, start=1))
    answer = _ask(input_fn, f"Strategy ({listing})", "1")
    if answer is None:
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1]
    return next((s for s in options if s.value == answer), None)


def render_metrics(m: BacktestMetrics) -> str:
    """Two-column table of every metric."""
    rows = [
        ["Total trades", str(m.total_trades)],
        ["Winners / losers", f"{m.winners} / {m.losers}"],
        ["Win rate", _num(m.win_rate and m.win_rate * 100, "{:.1f}%")],
        ["Average winner", _num(m.avg_winner, "{:,.2f}")],
        ["Average loser", _num(m.avg_loser, "{:,.2f}")],
        ["Average return per trade", _num(m.avg_return_pct, "{:+.3f}%")],
        ["Expectancy ($ per trade)", _num(m.expectancy, "{:+,.2f}")],
        [
            "Expectancy (R per trade)",
            _num(m.expectancy_r, "{:+.3f}")
            + (f" +/- {m.expectancy_r_stderr:.3f} (1 SE)" if m.expectancy_r_stderr else ""),
        ],
        ["Profit factor", _num(m.profit_factor)],
        ["Max drawdown", f"{m.max_drawdown_pct:.2f}%"],
        ["Sharpe (annualized)", _num(m.sharpe)],
        ["Sortino (annualized)", _num(m.sortino)],
        ["Cumulative return", f"{m.cumulative_return_pct:+.2f}%"],
        ["Net P&L", f"{m.net_pnl:+,.2f}"],
        ["Total costs", f"{m.total_costs:,.2f}"],
        ["Time in market", f"{m.exposure_pct:.1f}%"],
        ["Average bars held", _num(m.avg_bars_held, "{:.1f}")],
        ["Buy & hold (same symbols)", _num(m.buy_and_hold_return_pct, "{:+.2f}%")],
    ]
    return format_table(["Metric", "Value"], rows, left=frozenset({0, 1}))


def render_backtest(result: BacktestResult, caveat: str | None = None) -> str:
    """Format one backtest run."""
    cfg = result.config
    reasons: dict[str, int] = {}
    for t in result.trades:
        reasons[t.exit_reason] = reasons.get(t.exit_reason, 0) + 1
    lines = [
        "",
        *_caveat_line(caveat),
        f"BACKTEST: {cfg.strategy.value} on {cfg.timeframe.value} bars, "
        f"{len(result.symbols)} symbols, capital {cfg.starting_capital:,.0f} "
        f"(equal sleeves), sizing {cfg.sizing.value}",
        f"Costs: commission {cfg.costs.commission_per_share}/share (min "
        f"{cfg.costs.min_commission}), slippage {cfg.costs.slippage_bps:g} bps, fees "
        f"{cfg.costs.other_cost_bps:g} bps. Entry at next bar open; stop assumed first "
        "when stop and target share a bar.",
        "",
        render_metrics(result.metrics),
        "",
        "Exit reasons: " + (", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) or "none"),
        "Skipped signals: "
        + (", ".join(f"{k} {v}" for k, v in sorted(result.skipped.items())) or "none"),
    ]
    lines += [f"Data error ({s}): {e}" for s, e in result.errors.items()]
    if result.trades:
        rows = [
            [
                t.symbol,
                pd.Timestamp(t.entry_time).strftime("%Y-%m-%d %H:%M"),
                f"{t.entry_price:,.2f}",
                f"{t.exit_price:,.2f}",
                t.exit_reason,
                str(t.quantity),
                f"{t.net_pnl:+,.2f}",
                f"{t.r_multiple:+.2f}",
            ]
            for t in result.trades[-5:]
        ]
        lines += [
            "",
            "Last 5 trades:",
            format_table(
                ["Symbol", "Entry time", "Entry", "Exit", "Reason", "Qty", "Net P&L", "R"],
                rows,
                left=frozenset({0, 4}),
            ),
        ]
    lines += ["", BACKTEST_DISCLAIMER]
    return "\n".join(lines)


def _watchlist(settings: Settings) -> tuple[MarketDataProvider, list[str]]:
    provider = create_provider(settings)
    return provider, list(settings.watchlist) or provider.list_symbols()


def run_backtests_menu(settings: Settings, input_fn: InputFn) -> str:
    """Menu 5: backtest one strategy on the watchlist."""
    try:
        provider, symbols = _watchlist(settings)
    except DataError as exc:
        return f"Run Backtests: {exc}"
    timeframe = _choose_timeframe(input_fn)
    if timeframe is None:
        return "Run Backtests: cancelled or invalid timeframe."
    strategy = _choose_strategy(input_fn, timeframe)
    if strategy is None:
        return "Run Backtests: cancelled or invalid strategy."
    config = BacktestConfig(
        strategy=strategy,
        timeframe=timeframe,
        starting_capital=settings.risk.account_equity,
        risk=settings.risk,
    )
    try:
        result = run_backtest(provider, symbols, config)
    except (DataError, ValueError) as exc:
        return f"Run Backtests: {exc}"
    run_id = _safe_save(settings, lambda st: st.save_backtest(result))
    saved = f"\nSaved as backtest run #{run_id} (menu 7)." if run_id else ""
    charts = _chart_line(
        lambda: plot_equity_curve(result, settings.output_dir, caveat=_caveat(settings))
    )
    traded = next((t.symbol for t in result.trades), None)
    if traded is not None:
        charts += _chart_line(
            lambda: plot_price_chart(
                provider.get_bars(traded, timeframe),
                traded,
                timeframe,
                settings.output_dir,
                trades=[t for t in result.trades if t.symbol == traded],
                caveat=f"Backtest trades ({strategy.value})",
            )
        )
    return render_backtest(result, data_caveat(settings)) + saved + charts


def render_comparison(
    results: list[BacktestResult],
    by_period: Mapping[str, list[BacktestResult]],
    caveat: str | None = None,
) -> str:
    """Side-by-side strategy table, plus expectancy per chronological period."""
    headers = [
        "Strategy",
        "Trades",
        "Win%",
        "Exp R",
        "SE",
        "PF",
        "MaxDD%",
        "Sharpe",
        "Sortino",
        "Return%",
        "Costs",
        "Train R",
        "Valid R",
        "Test R",
    ]
    rows = []
    for i, r in enumerate(results):
        m = r.metrics
        period_r = [
            _num(by_period[name][i].metrics.expectancy_r, "{:+.2f}")
            + f" ({by_period[name][i].metrics.total_trades})"
            for name in ("train", "validation", "test")
        ]
        rows.append(
            [
                r.config.strategy.value,
                str(m.total_trades),
                _num(m.win_rate and m.win_rate * 100, "{:.0f}"),
                _num(m.expectancy_r, "{:+.3f}"),
                _num(m.expectancy_r_stderr, "{:.3f}"),
                _num(m.profit_factor),
                f"{m.max_drawdown_pct:.2f}",
                _num(m.sharpe),
                _num(m.sortino),
                f"{m.cumulative_return_pct:+.2f}",
                f"{m.total_costs:,.0f}",
                *period_r,
            ]
        )
    cfg = results[0].config if results else None
    title = (
        f"STRATEGY COMPARISON ({cfg.timeframe.value} bars, identical costs and sizing)"
        if cfg
        else "STRATEGY COMPARISON"
    )
    return "\n".join(
        [
            "",
            *_caveat_line(caveat),
            title,
            format_table(headers, rows, left=frozenset({0})),
            "",
            "Exp R = mean R-multiple per trade; SE = its standard error. Train/Valid/Test R =",
            "expectancy in each chronological period (trades in brackets). A strategy whose edge",
            "does not persist across periods, or whose |Exp R| < 2 SE, shows no reliable edge.",
            "",
            BACKTEST_DISCLAIMER,
        ]
    )


def render_experiment(report: ExperimentReport, caveat: str | None = None) -> str:
    """Format a parameter experiment."""
    lines = [
        "",
        *_caveat_line(caveat),
        f"PARAMETER EXPERIMENT: {report.strategy.value} (select on validation "
        f"{report.selection_metric}, min {report.min_trades} trades per period)",
        "Periods: " + ", ".join(f"{p.name} {p.start}..{p.end}" for p in report.periods),
        f"Combinations: {report.combinations_tried} evaluated, "
        f"{report.invalid_combinations} invalid skipped",
        "",
    ]
    rows = [
        [
            ", ".join(f"{k.split('.')[-1]}={v}" for k, v in t.params.items()),
            str(t.train.total_trades),
            _num(t.train.expectancy_r, "{:+.3f}"),
            str(t.validation.total_trades),
            _num(t.validation.expectancy_r, "{:+.3f}"),
            "yes" if t.eligible else "no",
            "<-" if report.selected is not None and t.params == report.selected.params else "",
        ]
        for t in report.trials
    ]
    lines.append(
        format_table(
            ["Parameters", "Train n", "Train R", "Valid n", "Valid R", "Eligible", "Pick"],
            rows,
            left=frozenset({0, 6}),
        )
    )
    if report.selected is not None and report.test is not None:
        t = report.test
        lines += [
            "",
            f"Selected: {report.selected.params}",
            f"Test period (evaluated once): {t.total_trades} trades, expectancy "
            f"{_num(t.expectancy_r, '{:+.3f}')}R (SE {_num(t.expectancy_r_stderr, '{:.3f}')}), "
            f"PF {_num(t.profit_factor)}, return {t.cumulative_return_pct:+.2f}%",
            f"Median validation {report.selection_metric} across eligible combinations: "
            f"{_num(report.median_validation_score, '{:+.3f}')}",
        ]
    lines += ["", "Warnings:"] + [f"  - {w}" for w in report.warnings]
    lines += ["", BACKTEST_DISCLAIMER]
    return "\n".join(lines)


def compare_strategies_menu(settings: Settings, input_fn: InputFn) -> str:
    """Menu 6: compare all strategies, or run a parameter experiment for one."""
    try:
        provider, symbols = _watchlist(settings)
    except DataError as exc:
        return f"Compare Strategies: {exc}"
    mode = _ask(input_fn, "1 = compare all strategies, 2 = parameter experiment", "1")
    if mode not in {"1", "2"}:
        return "Compare Strategies: cancelled or invalid choice."
    timeframe = _choose_timeframe(input_fn)
    if timeframe is None:
        return "Compare Strategies: cancelled or invalid timeframe."
    base = BacktestConfig(
        strategy=strategies_for(timeframe)[0],
        timeframe=timeframe,
        starting_capital=settings.risk.account_equity,
        risk=settings.risk,
    )
    try:
        periods = chronological_split(combined_sessions(provider, symbols, timeframe))
        if mode == "1":
            results = compare_strategies(provider, symbols, base)
            detections = detect_all(provider, symbols, timeframe, base.patterns)
            by_period: dict[str, list[BacktestResult]] = {
                str(p.name): [
                    run_period(provider, symbols, r.config, p, detections) for r in results
                ]
                for p in periods
            }

            def save_all(st: Storage) -> int:
                for r in results:
                    st.save_backtest(r, "comparison:full")
                for name, runs in by_period.items():
                    for r in runs:
                        st.save_backtest(r, f"comparison:{name}")
                return len(results)

            _safe_save(settings, save_all)
            chart = _chart_line(
                lambda: plot_strategy_comparison(
                    by_period, settings.output_dir, caveat=_caveat(settings)
                )
            )
            return render_comparison(results, by_period, data_caveat(settings)) + chart
        strategy = _choose_strategy(input_fn, timeframe)
        if strategy is None:
            return "Compare Strategies: cancelled or invalid strategy."
        report = parameter_experiment(
            provider,
            symbols,
            base.model_copy(update={"strategy": strategy}),
            DEFAULT_GRIDS[strategy],
            periods,
        )
        experiment_id = _safe_save(settings, lambda st: st.save_experiment(report))
        saved = f"\nSaved as experiment #{experiment_id}." if experiment_id else ""
        return render_experiment(report, data_caveat(settings)) + saved
    except (DataError, ValueError) as exc:
        return f"Compare Strategies: {exc}"


def view_strategy_performance(settings: Settings, input_fn: InputFn) -> str:
    """Menu 7: stored backtest runs, comparable side by side."""
    runs = _safe_save(settings, lambda st: st.list_backtests(limit=30))
    if runs is None:
        return "View Strategy Performance: the database could not be opened."
    if not runs:
        return "View Strategy Performance: no stored backtests yet. Run menu 5 or 6 first."
    rows = [
        [
            str(r["id"]),
            r["created_at"][:16].replace("T", " "),
            r["strategy"],
            r["timeframe"],
            r["label"] or "-",
            f"{r['period_start'] or 'all'}..{r['period_end'] or ''}".rstrip("."),
            str(r["total_trades"]),
            _num(r["expectancy_r"], "{:+.3f}"),
            _num(r["sharpe"]),
            f"{r['max_drawdown_pct']:.2f}",
            f"{r['cumulative_return_pct']:+.2f}",
        ]
        for r in runs
    ]
    lines = [
        "",
        "STORED BACKTESTS (newest first)",
        format_table(
            [
                "Run",
                "Saved (UTC)",
                "Strategy",
                "TF",
                "Label",
                "Period",
                "Trades",
                "Exp R",
                "Sharpe",
                "MaxDD%",
                "Return%",
            ],
            rows,
            left=frozenset({2, 4, 5}),
        ),
    ]
    answer = _ask(input_fn, "Run number for its trades (Enter to skip)", "skip")
    if answer and answer.isdigit():
        trades = _safe_save(settings, lambda st: st.backtest_trades(int(answer))) or []
        if not trades:
            lines.append(f"No trades stored for run #{answer}.")
        else:
            trade_rows = [
                [
                    t["symbol"],
                    t["entry_time"][:16],
                    t["exit_time"][:16],
                    f"{t['net_pnl']:+,.2f}",
                    f"{t['r_multiple']:+.2f}",
                ]
                for t in trades[-20:]
            ]
            lines += [
                "",
                f"Run #{answer}: last {len(trade_rows)} of {len(trades)} trades",
                format_table(
                    ["Symbol", "Entry", "Exit", "Net P&L", "R"], trade_rows, left=frozenset({0})
                ),
            ]
    lines += ["", BACKTEST_DISCLAIMER]
    return "\n".join(lines)


def render_account(settings: Settings, storage: Storage, broker: SimulatedBroker) -> str:
    """The simulated account: balances, positions and working orders."""
    snapshot = broker.account_snapshot()
    exposure = portfolio_exposure(snapshot.to_account_state(), settings.risk)
    positions = broker.open_positions()
    unrealized = sum(p["unrealized_pnl"] for p in positions)
    lines = [
        "",
        f"SIMULATED PAPER ACCOUNT {broker.account_id()} (no real money; fills are simulated "
        "from historical bars)",
        f"Cash {broker.cash():,.2f} | equity {snapshot.equity:,.2f} | started with "
        f"{broker.starting_cash:,.2f}",
        f"Realized P&L {broker.realized_pnl():+,.2f} | unrealized {unrealized:+,.2f} | "
        f"today {snapshot.daily_pnl:+,.2f} | daily-loss room {exposure.remaining_daily_loss:,.2f}",
        f"Exposure {exposure.total_exposure:,.2f} ({exposure.total_exposure_pct:.1f}% of "
        f"equity) | open risk {exposure.open_risk:,.2f} ({exposure.open_risk_pct:.2f}%)",
        "Simulated order entry: "
        + ("ENABLED" if orders_enabled(settings, storage) else "disabled (enable in Settings)"),
    ]
    if positions:
        rows = [
            [
                p["symbol"],
                p["timeframe"],
                f"{p['filled_quantity']:,}",
                f"{p['avg_entry_price']:,.2f}",
                f"{p['last_price']:,.2f}",
                f"{p['stop_loss']:,.2f}",
                f"{p['target']:,.2f}",
                f"{p['unrealized_pnl']:+,.2f}",
            ]
            for p in positions
        ]
        lines += [
            "",
            "Open SIMULATED positions:",
            format_table(
                ["Symbol", "TF", "Qty", "Avg entry", "Last", "Stop", "Target", "Unrealized"],
                rows,
                left=frozenset({0}),
            ),
        ]
    else:
        lines.append("No open simulated positions.")
    working = storage.sim_orders(["working", "partially_filled"])
    if working:
        rows = [
            [
                f"SIM-{o['id']}",
                o["symbol"],
                o["entry_type"],
                "-" if o["limit_price"] is None else f"{o['limit_price']:,.2f}",
                f"{o['filled_quantity']:,}/{o['quantity']:,}",
                o["message"],
            ]
            for o in working
        ]
        lines += [
            "",
            "Working SIMULATED entries:",
            format_table(
                ["Order", "Symbol", "Type", "Limit", "Filled", "Status"],
                rows,
                left=frozenset({0, 1, 2, 5}),
            ),
        ]
    return "\n".join(lines)


def view_account(settings: Settings, input_fn: InputFn, output: OutputFn) -> str:
    """Menu 8: evaluate the simulation, show the account, offer advance and reset."""
    try:
        with _simulation(settings) as (storage, broker):
            if broker is None:
                return "View Simulated Paper Account: market data could not be loaded."
            if not isinstance(broker, SimulatedBroker) or not broker.is_simulated():
                return (
                    "View Simulated Paper Account: the configured broker is not the "
                    "in-program simulation; refused."
                )
            output("\n".join(_evaluate(settings, storage, broker)))
            output(render_account(settings, storage, broker))
            answer = _ask(
                input_fn,
                "A = advance simulation to the latest data, R = reset simulated account, "
                "Enter = back",
                "back",
            )
            choice = (answer or "").strip().upper()
            if choice == "A":
                lines = _evaluate(settings, storage, broker)
                return "\n".join(lines) + "\n" + render_account(settings, storage, broker)
            if choice == "R":
                confirm = _ask(
                    input_fn,
                    "Type RESET to erase all simulated orders, fills and history",
                    "cancel",
                )
                if confirm != "RESET":
                    return "Reset cancelled; nothing was changed."
                broker.reset(settings.risk.account_equity)
                _evaluate(settings, storage, broker)
                return (
                    f"Simulated account reset to {settings.risk.account_equity:,.2f} cash. "
                    "Open simulated orders were cancelled."
                )
            return ""
    except (sqlite3.Error, OSError) as exc:
        return f"View Simulated Paper Account: database problem ({type(exc).__name__})."


def _stored_signal_time(row: dict[str, Any]) -> str:
    """Readable signal time of a stored candidate: date for daily, date + time intraday."""
    stamp = str(row["detected_at"]).replace("T", " ")
    return stamp[:10] if row["timeframe"] == BarSize.DAY_1.value else stamp[:16]


def draft_order(settings: Settings, input_fn: InputFn, output: OutputFn) -> str:
    """Menu 9: draft a SIMULATED bracket order from a stored candidate; place it after YES."""
    candidates = _safe_save(settings, lambda st: st.latest_candidates(limit=10))
    if not candidates:
        return "Draft Paper Order: no stored candidates. Run menu 2 (or 3) first."
    rows = [
        [
            str(i),
            c["symbol"],
            c["pattern"],
            c["timeframe"],
            _stored_signal_time(c),
            f"{c['entry']:,.2f}",
            f"{c['stop_loss']:,.2f}",
            f"{c['target']:,.2f}",
            f"{c['total_score']:.1f}",
        ]
        for i, c in enumerate(candidates, start=1)
    ]
    output(
        "\nLATEST STORED CANDIDATES (saved "
        + candidates[0]["created_at"][:16].replace("T", " ")
        + " UTC)\n"
        + format_table(
            ["#", "Symbol", "Pattern", "TF", "Signal bar", "Entry", "Stop", "Target", "Score"],
            rows,
            left=frozenset({1, 2}),
        )
    )
    answer = _ask(input_fn, "Candidate number to draft (Enter to cancel)", "cancel")
    if answer is None or not answer.isdigit() or not 1 <= int(answer) <= len(candidates):
        return "Draft Paper Order: cancelled."
    chosen = candidates[int(answer) - 1]
    kind = _ask(input_fn, "Entry type: limit at the planned entry, or market", "limit") or ""
    kind = kind.strip().lower()
    if kind not in {"limit", "market"}:
        return "Draft Paper Order: entry type must be limit or market."
    entry_type = EntryType(kind)
    timeframe = BarSize(chosen["timeframe"])
    proposal_entry = float(chosen["entry"])
    if entry_type is EntryType.MARKET:
        try:
            bars = create_provider(settings).get_bars(chosen["symbol"], timeframe)
        except DataError as exc:
            return f"Draft Paper Order: {exc}"
        proposal_entry = float(bars["close"].iloc[-1])
        if not chosen["stop_loss"] < proposal_entry < chosen["target"]:
            return (
                f"Draft Paper Order: the latest close {proposal_entry:,.2f} is outside the "
                f"stop/target ({chosen['stop_loss']:,.2f}/{chosen['target']:,.2f}); not drafted."
            )
    proposal = TradeProposal(
        symbol=chosen["symbol"],
        entry=proposal_entry,
        stop_loss=chosen["stop_loss"],
        target=chosen["target"],
    )
    source = f"{chosen['pattern']} {chosen['timeframe']} {_stored_signal_time(chosen)}"
    try:
        with _simulation(settings) as (storage, broker):
            manager = OrderManager(
                broker, orders_enabled(settings, storage), settings.risk, storage
            )
            try:
                assessment, draft = manager.draft(proposal, source, timeframe, entry_type)
            except OrderSafetyError as exc:
                return f"Draft Paper Order: not drafted: {exc}."
            lines = [
                "",
                f"SIMULATED ORDER PREVIEW: {chosen['symbol']} ({source})",
                *render_risk(assessment, "  "),
            ]
            if draft is None:
                lines.append(
                    "Not drafted: the risk check rejected this trade (see FAIL lines above)."
                )
                return "\n".join(lines)
            summary = draft.summary()
            width = max(len(k) for k in summary)
            lines += ["", "SIMULATED PAPER ORDER (bracket: entry + stop-loss + target):"]
            lines += [f"  {k:<{width}}  {v}" for k, v in summary.items()]
            if entry_type is EntryType.MARKET:
                lines.append(
                    "  Market entries fill at the latest close plus slippage (optimistic)."
                )
            order_id = manager.save_draft(draft)
            lines.append(f"Saved as draft order #{order_id}.")
            blockers = manager.submission_blockers()
            if blockers:
                lines.append("Not placed: " + "; ".join(blockers) + ".")
                return "\n".join(lines)
            output("\n".join(lines))

            def confirm(prompt: str) -> str:
                try:
                    return input_fn(prompt)
                except EOFError:
                    return ""

            result = manager.submit(draft, confirm, order_id)
            detail = f" (filled {result.filled_quantity})" if result.filled_quantity else ""
            outcome = f"Order #{order_id}: {result.status.value}{detail}: {result.message}"
            if result.submitted:
                outcome = "\n".join([*_evaluate(settings, storage, broker), outcome])
            return outcome
    except (sqlite3.Error, OSError) as exc:
        return f"Draft Paper Order: database problem ({type(exc).__name__})."


def view_trade_history(settings: Settings, input_fn: InputFn) -> str:
    """Menu 10: simulated orders, their status history and fills."""
    try:
        with _simulation(settings) as (storage, broker):
            lines = _evaluate(settings, storage, broker)
            orders = storage.list_orders(limit=30)
            if not orders:
                return "\n".join(
                    [*lines, "View Trade History: no orders yet. Draft one with menu 9."]
                )
            rows = [
                [
                    str(o["id"]),
                    o["created_at"][:16].replace("T", " "),
                    o["symbol"],
                    o["status"],
                    f"{o['quantity']:,}",
                    f"{o['filled_quantity']:,}",
                    f"{o['entry_price']:,.2f}",
                    f"{o['stop_loss']:,.2f}",
                    f"{o['target']:,.2f}",
                    f"{o['max_loss']:,.2f}",
                    (o["broker_ids_json"] and json.loads(o["broker_ids_json"])["parent_id"]) or "-",
                ]
                for o in orders
            ]
            lines += [
                "",
                "SIMULATED ORDERS (newest first)",
                format_table(
                    [
                        "#",
                        "Created (UTC)",
                        "Symbol",
                        "Status",
                        "Qty",
                        "Filled",
                        "Entry",
                        "Stop",
                        "Target",
                        "Max loss",
                        "Sim order",
                    ],
                    rows,
                    left=frozenset({2, 3, 10}),
                ),
            ]
            answer = _ask(
                input_fn, "Order number for its history and fills (Enter to skip)", "skip"
            )
            if answer and answer.isdigit():
                order = storage.get_order(int(answer))
                events = storage.order_events(int(answer))
                if order is None or not events:
                    lines.append(f"No history for order #{answer}.")
                for e in events:
                    lines.append(
                        f"  {e['created_at'][:19].replace('T', ' ')}  {e['status']:<16} "
                        f"filled {e['filled_quantity']}  {e['message']}"
                    )
                if order is not None and order.get("broker_ids_json"):
                    parent = json.loads(order["broker_ids_json"])["parent_id"]
                    if parent.startswith("SIM-"):
                        fills = storage.sim_fills(int(parent[4:]))
                        if fills:
                            lines.append("  Simulated fills:")
                        lines += [
                            f"    {f['bar_time'][:16].replace('T', ' ')}  {f['side']:<4} "
                            f"{f['quantity']:>6,} @ {f['price']:,.2f}  commission "
                            f"{f['commission']:.2f}  ({f['reason']})"
                            for f in fills
                        ]
            return "\n".join(lines)
    except (sqlite3.Error, OSError) as exc:
        return f"View Trade History: database problem ({type(exc).__name__})."


def settings_menu(settings: Settings, input_fn: InputFn) -> str:
    """Menu 11: show settings; enable or disable simulated order entry."""
    try:
        with _simulation(settings) as (storage, _broker):
            text = render_settings(settings, orders_enabled(settings, storage))
            answer = _ask(
                input_fn,
                "Type ENABLE or DISABLE to change simulated order entry (Enter to return)",
                "",
            )
            if answer == "ENABLE":
                storage.sim_set_state("orders_enabled", "true")
                return text + "\nSimulated order entry ENABLED (each order still needs YES)."
            if answer == "DISABLE":
                storage.sim_set_state("orders_enabled", "false")
                return text + "\nSimulated order entry disabled."
            return text
    except (sqlite3.Error, OSError):
        return render_settings(settings)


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
    if item.key == "2":
        result = view_candidates(settings, input_fn, output)
        if result:
            output(result)
        return True
    if item.key == "3":
        result = analyze_stock(settings, input_fn, output)
        if result:
            output(result)
        return True
    if item.key == "4":
        output(view_indicators(settings, input_fn))
        return True
    if item.key == "5":
        output(run_backtests_menu(settings, input_fn))
        return True
    if item.key == "6":
        output(compare_strategies_menu(settings, input_fn))
        return True
    if item.key == "7":
        output(view_strategy_performance(settings, input_fn))
        return True
    if item.key == "8":
        result = view_account(settings, input_fn, output)
        if result:
            output(result)
        return True
    if item.key == "9":
        output(draft_order(settings, input_fn, output))
        return True
    if item.key == "10":
        output(view_trade_history(settings, input_fn))
        return True
    if item.key == "11":
        output(settings_menu(settings, input_fn))
        return True
    output(f"{item.label}: not implemented yet (planned for {item.planned_stage}).")
    return True


def run(settings: Settings, input_fn: InputFn = input, output: OutputFn = print) -> None:
    """Run the interactive menu loop until the user quits or input ends."""
    output(BANNER)
    caveat = data_caveat(settings)
    if caveat:
        output(f"Data: {caveat}.")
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
    configure_logging(settings.log_level, settings.log_file)
    logger.info("app_start version=%s data_source=%s", __version__, settings.data_source.value)
    try:
        run(settings)
    except KeyboardInterrupt:
        print("\nInterrupted. Goodbye.")
    return 0
