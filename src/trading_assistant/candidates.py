"""Candidate pipeline: scan -> detect patterns -> score -> rank.

This module joins the core pieces together without any UI code, so the
terminal menu and a future dashboard call the same functions.

Roles:

* The **scanner** applies hard eligibility filters (price range, liquidity).
  By default the candidate pipeline does *not* require relative volume >= 1,
  because activity is a scoring component; excluding on it as well would
  count it twice.
* **Pattern detection** runs on daily bars and, where available, intraday
  bars. Only signals on the most recent bars are kept: an old signal is not a
  current setup.
* **Scoring** ranks every recent setup across all symbols.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from trading_assistant.backtesting import (
    BacktestConfig,
    detect_all,
    run_backtest,
    strategies_for,
)
from trading_assistant.data_provider import (
    BarSize,
    DataError,
    DataUnavailableError,
    MarketDataProvider,
)
from trading_assistant.patterns import (
    PatternConfig,
    PatternResult,
    bars_ago,
    detect_patterns,
    recent_results,
)
from trading_assistant.scanner import ScanCriteria, ScanResult, scan_watchlist
from trading_assistant.scoring import (
    HistoricalPerformance,
    ScoredCandidate,
    ScoringConfig,
    ScoringInput,
    rank_candidates,
)
from trading_assistant.symbols import InvalidSymbolError, normalize_symbol

logger = logging.getLogger(__name__)


class CandidateConfig(BaseModel):
    """Configuration of the candidate pipeline."""

    model_config = ConfigDict(frozen=True)

    scan: ScanCriteria = ScanCriteria(min_relative_volume=0.0)
    patterns: PatternConfig = PatternConfig()
    scoring: ScoringConfig = ScoringConfig()
    intraday_bar_size: BarSize = BarSize.MIN_5
    daily_recent_bars: int = Field(default=3, ge=1)
    intraday_recent_bars: int = Field(default=6, ge=1)
    #: Feed backtest results into the historical_performance score component.
    use_backtest_history: bool = True


class SymbolAnalysis(BaseModel):
    """Recent setups for one symbol, scored, plus anything that could not be done."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    last_daily_close: float | None
    scored: tuple[ScoredCandidate, ...]
    bars_ago: dict[str, int]
    notes: tuple[str, ...]


class CandidateReport(BaseModel):
    """Ranked candidates across the watchlist."""

    model_config = ConfigDict(frozen=True)

    scan: ScanResult
    candidates: tuple[ScoredCandidate, ...]
    bars_ago: dict[str, int]
    notes: dict[str, tuple[str, ...]]


def history_key(pattern: str, timeframe: str) -> str:
    """Key of :func:`strategy_history` results, e.g. ``breakout|1d``."""
    return f"{pattern}|{timeframe}"


def strategy_history(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    timeframes: Sequence[BarSize] = (BarSize.DAY_1, BarSize.MIN_5),
    base: BacktestConfig | None = None,
) -> dict[str, HistoricalPerformance]:
    """Backtest every strategy on ``symbols`` and summarize it for scoring.

    This is past performance on the same watchlist (in-sample), not a forecast.
    Strategies with no trades, or data that is unavailable, are left out.
    """
    out: dict[str, HistoricalPerformance] = {}
    patterns = (base or BacktestConfig(strategy=strategies_for(BarSize.DAY_1)[0])).patterns
    for timeframe in timeframes:
        detections = detect_all(provider, symbols, timeframe, patterns)
        for strategy in strategies_for(timeframe):
            config = (base or BacktestConfig(strategy=strategy)).model_copy(
                update={"strategy": strategy, "timeframe": timeframe}
            )
            try:
                result = run_backtest(provider, symbols, config, detections)
            except (DataError, ValueError) as exc:
                logger.info("history_skipped strategy=%s reason=%s", strategy.value, exc)
                continue
            m = result.metrics
            if m.total_trades and m.expectancy_r is not None and m.win_rate is not None:
                out[history_key(strategy.value, timeframe.value)] = HistoricalPerformance(
                    trades=m.total_trades, expectancy_r=m.expectancy_r, win_rate=m.win_rate
                )
    return out


def _historical_for(
    result: PatternResult, historical: Mapping[str, HistoricalPerformance] | None
) -> HistoricalPerformance | None:
    if not historical:
        return None
    return historical.get(history_key(result.pattern.value, result.timeframe.value))


def result_key(result: PatternResult) -> str:
    """Stable identifier of one detection."""
    return (
        f"{result.symbol}|{result.pattern.value}|{result.timeframe.value}|"
        f"{pd.Timestamp(result.detected_at).isoformat()}"
    )


def _recent_setups(
    provider: MarketDataProvider,
    symbol: str,
    config: CandidateConfig,
) -> tuple[list[PatternResult], dict[str, int], list[str], float | None]:
    results: list[PatternResult] = []
    ages: dict[str, int] = {}
    notes: list[str] = []
    daily = provider.get_daily_bars(symbol)
    last_close = float(daily["close"].iloc[-1])
    plans = [(daily, BarSize.DAY_1, config.daily_recent_bars)]
    try:
        intraday = provider.get_intraday_bars(symbol, config.intraday_bar_size)
        plans.append((intraday, config.intraday_bar_size, config.intraday_recent_bars))
    except DataError as exc:
        notes.append(f"intraday patterns skipped: {exc}")
    for bars, timeframe, last_n in plans:
        found = detect_patterns(bars, symbol, timeframe, config.patterns)
        for result in recent_results(found, bars, last_n):
            results.append(result)
            ages[result_key(result)] = bars_ago(result, bars)
    return results, ages, notes, last_close


def analyze_symbol(
    provider: MarketDataProvider,
    symbol: str,
    config: CandidateConfig | None = None,
    avg_dollar_volume: float | None = None,
    historical: Mapping[str, HistoricalPerformance] | None = None,
) -> SymbolAnalysis:
    """Detect and score recent setups for a single symbol.

    Raises:
        DataError: If the symbol has no daily data.
    """
    cfg = config or CandidateConfig()
    try:
        symbol = normalize_symbol(symbol)
    except InvalidSymbolError as exc:
        raise DataUnavailableError(str(exc)) from None
    results, ages, notes, last_close = _recent_setups(provider, symbol, cfg)
    if avg_dollar_volume is None:
        try:
            scan = scan_watchlist(provider, [symbol], cfg.scan)
            metrics = scan.candidates + scan.rejected
            if metrics:
                avg_dollar_volume = metrics[0].avg_dollar_volume
        except DataError as exc:  # pragma: no cover - scan_watchlist records errors itself
            notes.append(f"liquidity unavailable: {exc}")
    scored = rank_candidates(
        [
            ScoringInput(
                pattern=r,
                avg_dollar_volume=avg_dollar_volume,
                historical=_historical_for(r, historical),
            )
            for r in results
        ],
        cfg.scoring,
    )
    return SymbolAnalysis(
        symbol=symbol.upper(),
        last_daily_close=last_close,
        scored=tuple(scored),
        bars_ago=ages,
        notes=tuple(notes),
    )


def find_candidates(
    provider: MarketDataProvider,
    symbols: Iterable[str],
    config: CandidateConfig | None = None,
    historical: Mapping[str, HistoricalPerformance] | None = None,
) -> CandidateReport:
    """Scan the watchlist, detect recent setups on eligible symbols, and rank them all.

    Backtest history for the scoring component is computed on the eligible
    symbols unless ``historical`` is supplied or the config disables it.
    """
    cfg = config or CandidateConfig()
    scan = scan_watchlist(provider, symbols, cfg.scan)
    if historical is None and cfg.use_backtest_history and scan.candidates:
        historical = strategy_history(
            provider,
            [m.symbol for m in scan.candidates],
            (BarSize.DAY_1, cfg.intraday_bar_size),
        )
    inputs: list[ScoringInput] = []
    ages: dict[str, int] = {}
    notes: dict[str, tuple[str, ...]] = {}
    for metrics in scan.candidates:
        try:
            results, symbol_ages, symbol_notes, _ = _recent_setups(provider, metrics.symbol, cfg)
        except DataError as exc:
            notes[metrics.symbol] = (f"skipped: {exc}",)
            continue
        ages.update(symbol_ages)
        if symbol_notes:
            notes[metrics.symbol] = tuple(symbol_notes)
        inputs += [
            ScoringInput(
                pattern=r,
                avg_dollar_volume=metrics.avg_dollar_volume,
                historical=_historical_for(r, historical),
            )
            for r in results
        ]
    ranked = rank_candidates(inputs, cfg.scoring)
    logger.info(
        "candidates_ranked symbols=%d eligible=%d setups=%d",
        len(scan.candidates) + len(scan.rejected) + len(scan.errors),
        len(scan.candidates),
        len(ranked),
    )
    return CandidateReport(scan=scan, candidates=tuple(ranked), bars_ago=ages, notes=notes)
