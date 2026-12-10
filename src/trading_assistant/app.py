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
from trading_assistant.candidates import (
    CandidateConfig,
    CandidateReport,
    SymbolAnalysis,
    analyze_symbol,
    find_candidates,
    result_key,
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
from trading_assistant.risk_management import (
    AccountState,
    TradeProposal,
    TradeRiskAssessment,
    assess_trade,
)
from trading_assistant.scanner import ScanMetrics, ScanResult, scan_watchlist
from trading_assistant.scoring import ScoredCandidate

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
    MenuItem("2", "View Trading Candidates", "Stage 4"),
    MenuItem("3", "Analyze Individual Stock", "Stage 4"),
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


FLAT_ACCOUNT_NOTE = (
    "Sizing assumes a flat account with ACCOUNT_EQUITY and no open positions or P&L today;\n"
    "live positions arrive with IBKR (Stage 2B) and paper orders (Stage 8)."
)


def _assess(candidate: ScoredCandidate, limits: RiskSettings) -> TradeRiskAssessment:
    return assess_trade(
        TradeProposal.from_pattern(candidate.pattern), AccountState.flat(limits), limits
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


def _candidate_row(candidate: ScoredCandidate, age: int | None, limits: RiskSettings) -> list[str]:
    p = candidate.pattern
    risk = _assess(candidate, limits)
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
    "Score = weighted 0-100 heuristic (not a probability); spread and\n"
    "backtest history are excluded until IBKR (Stage 2B) and backtests (Stage 7) exist.\n"
    "Qty = shares allowed by the risk limits (rej = rejected; menu 3 shows why).\n"
    + FLAT_ACCOUNT_NOTE
    + "\nNothing here is a recommendation to trade."
)


def render_candidates(report: CandidateReport, limits: RiskSettings | None = None) -> str:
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
            _candidate_row(c, report.bars_ago.get(result_key(c.pattern)), limits)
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
    return render_claude_analysis(analyst.analyze(payload), top)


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
    text = render_candidates(report, settings.risk)
    if input_fn is None:
        return text
    if output is not None:
        output(text)
        text = ""
    return text + _ask_claude(settings, report.candidates, report.bars_ago, provider, input_fn)


def render_analysis(
    analysis: SymbolAnalysis, config: CandidateConfig, limits: RiskSettings | None = None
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
        lines += render_risk(_assess(c, limits))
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
        FLAT_ACCOUNT_NOTE,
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
        analysis = analyze_symbol(provider, symbol, config)
    except DataError as exc:
        return f"Analyze Individual Stock: {exc}"
    text = render_analysis(analysis, config, settings.risk)
    if output is not None:
        output(text)  # show the breakdown before asking about Claude
        text = ""
    return text + _ask_claude(
        settings, analysis.scored, dict(analysis.bars_ago), provider, input_fn
    )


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
