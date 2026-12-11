"""Event-driven backtests of the rule-based strategies.

Every strategy is one pattern detector from :mod:`patterns`, traded with the
same levels, sizing and risk rules the live tool uses. See
``docs/backtesting.md`` for the full methodology.

Execution model (conservative by design):

* **Signals** come from :func:`patterns.detect_patterns`, which uses only bars
  up to the signal bar (tested by truncation invariance).
* **Entry** at the **next bar's open** plus slippage. If that open has already
  gapped through the stop or the target, the trade is skipped. Intraday entries
  must be in the same session as the signal.
* **Sizing**: by default :func:`risk_management.assess_trade` on the sleeve's
  equity at signal time, so a backtest trades exactly what the tool would
  approve. Trades it rejects are counted as skipped, with the reason.
* **Exits**, checked bar by bar from the entry bar:
  - gap through the stop at the open: exit at the (worse) open, with slippage;
  - gap through the target at the open: exit at the (better) open;
  - stop touched: exit at the stop, with slippage;
  - target touched: exit at the target (a resting limit order: no slippage);
  - **stop and target in the same bar: the stop is assumed first**
    (bar data cannot tell the order, so assume the worse outcome);
  - time exit after ``max_holding_bars``; intraday positions close at the
    session's last bar; everything closes at the end of the test period, so
    trades never leak across period boundaries.
* **Costs** per side: ``max(commission_per_share x qty, min_commission)`` plus
  ``other_cost_bps`` of notional; slippage of ``slippage_bps`` on market and stop
  fills.
* **Several symbols**: capital is split equally into one sleeve per symbol, one
  position at a time per sleeve; the portfolio equity is the sum of sleeves.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from trading_assistant.config import RiskSettings
from trading_assistant.data_provider import (
    BarSize,
    DataError,
    MarketDataProvider,
    to_market_timestamp,
)
from trading_assistant.patterns import (
    INTRADAY_ONLY,
    PatternConfig,
    PatternName,
    PatternResult,
    detect_patterns,
)
from trading_assistant.risk_management import AccountState, TradeProposal, assess_trade

logger = logging.getLogger(__name__)

TRADING_DAYS = 252

#: Strategies that can be backtested (every pattern).
STRATEGIES: tuple[PatternName, ...] = (
    PatternName.BREAKOUT,
    PatternName.BULL_FLAG,
    PatternName.OPENING_RANGE_BREAKOUT,
    PatternName.MA_CROSSOVER,
    PatternName.VOLUME_SPIKE,
    PatternName.VWAP_RECLAIM,
)


class CostModel(BaseModel):
    """Transaction costs. Defaults approximate a retail US equity broker."""

    model_config = ConfigDict(frozen=True)

    commission_per_share: float = Field(default=0.005, ge=0)
    min_commission: float = Field(default=1.0, ge=0)
    slippage_bps: float = Field(default=5.0, ge=0)
    other_cost_bps: float = Field(default=0.5, ge=0, description="Exchange/regulatory fees.")

    def side_cost(self, quantity: int, price: float) -> float:
        """Commission plus fees for one fill."""
        commission = max(self.commission_per_share * quantity, self.min_commission)
        return commission + self.other_cost_bps / 1e4 * quantity * price

    def round_trip_per_share(self, price: float) -> float:
        """Rough round-trip cost per share, used to keep sizing within budget."""
        return 2 * (
            self.commission_per_share + (self.slippage_bps + self.other_cost_bps) / 1e4 * price
        )


class SizingMode(StrEnum):
    """How many shares each trade uses."""

    RISK_LIMITS = "risk_limits"
    FIXED_SHARES = "fixed_shares"


class BacktestConfig(BaseModel):
    """Everything that defines one backtest run."""

    model_config = ConfigDict(frozen=True)

    strategy: PatternName
    timeframe: BarSize = BarSize.DAY_1
    starting_capital: float = Field(default=100_000.0, gt=0)
    start: date | None = None
    end: date | None = None
    costs: CostModel = CostModel()
    sizing: SizingMode = SizingMode.RISK_LIMITS
    fixed_shares: int = Field(default=100, ge=1)
    risk: RiskSettings = RiskSettings()
    patterns: PatternConfig = PatternConfig()
    max_holding_bars: int = Field(default=20, ge=1)
    exit_at_session_end: bool = True
    risk_free_rate: float = Field(default=0.0, ge=0, le=0.2)


class Trade(BaseModel):
    """One completed simulated trade."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    strategy: PatternName
    timeframe: BarSize
    signal_time: datetime
    entry_time: datetime
    entry_price: float
    exit_time: datetime
    exit_price: float
    exit_reason: str
    quantity: int
    stop_loss: float
    target: float
    gross_pnl: float
    costs: float
    net_pnl: float
    return_pct: float
    r_multiple: float
    bars_held: int


class BacktestMetrics(BaseModel):
    """Performance summary. ``None`` means undefined (e.g. no losing trades)."""

    model_config = ConfigDict(frozen=True)

    total_trades: int
    winners: int
    losers: int
    win_rate: float | None
    avg_winner: float | None
    avg_loser: float | None
    avg_return_pct: float | None
    expectancy: float | None
    expectancy_r: float | None
    expectancy_r_stderr: float | None = Field(
        default=None, description="Standard error of expectancy_r: std(R, ddof=1) / sqrt(n)."
    )
    profit_factor: float | None
    max_drawdown_pct: float
    sharpe: float | None
    sortino: float | None
    cumulative_return_pct: float
    net_pnl: float
    total_costs: float
    exposure_pct: float
    avg_bars_held: float | None
    buy_and_hold_return_pct: float | None


@dataclass(frozen=True)
class BacktestResult:
    """Trades, equity curve and metrics of a run."""

    config: BacktestConfig
    symbols: tuple[str, ...]
    trades: tuple[Trade, ...]
    equity: pd.Series
    metrics: BacktestMetrics
    skipped: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        """JSON-friendly summary for storage and comparison."""
        return {
            "strategy": self.config.strategy.value,
            "timeframe": self.config.timeframe.value,
            "symbols": list(self.symbols),
            "config": self.config.model_dump(mode="json"),
            "metrics": self.metrics.model_dump(mode="json"),
            "skipped": dict(self.skipped),
            "errors": dict(self.errors),
        }


# --- Simulation -------------------------------------------------------------------


@dataclass
class _SleeveRun:
    trades: list[Trade]
    equity: pd.Series
    skipped: Counter[str]
    bars_in_market: int
    total_bars: int
    buy_and_hold_pct: float | None


def _period_slice(bars: pd.DataFrame, config: BacktestConfig) -> tuple[int, int] | None:
    """Positions [first, last] of bars inside the configured date range."""
    index = pd.DatetimeIndex(bars.index)
    mask = np.ones(len(index), dtype=bool)
    if config.start is not None:
        mask &= index >= to_market_timestamp(config.start)
    if config.end is not None:
        mask &= index < to_market_timestamp(config.end) + pd.Timedelta(days=1)
    positions = np.flatnonzero(mask)
    if len(positions) == 0:
        return None
    return int(positions[0]), int(positions[-1])


def _simulate_sleeve(
    bars: pd.DataFrame,
    signals: Sequence[PatternResult],
    symbol: str,
    capital: float,
    config: BacktestConfig,
) -> _SleeveRun:
    span = _period_slice(bars, config)
    if span is None:
        raise DataError(f"no {config.timeframe.value} bars for {symbol} in the requested period")
    first, last = int(span[0]), int(span[1])
    index = pd.DatetimeIndex(bars.index)
    o = bars["open"].to_numpy(dtype=float)
    h = bars["high"].to_numpy(dtype=float)
    lo = bars["low"].to_numpy(dtype=float)
    c = bars["close"].to_numpy(dtype=float)
    session = index.normalize()
    intraday = config.timeframe.is_intraday
    session_codes = pd.factorize(session)[0]
    session_last = (
        pd.Series(np.arange(len(index))).groupby(session_codes).transform("max").to_numpy()
    )
    slip = config.costs.slippage_bps / 1e4

    equity = np.full(last - first + 1, np.nan)
    cash = capital
    trades: list[Trade] = []
    skipped: Counter[str] = Counter()
    free_from = first
    in_market = 0
    signal_index = pd.DatetimeIndex([pd.Timestamp(s.detected_at) for s in signals])
    positions = [int(p) for p in index.get_indexer(signal_index)]

    for signal, i in zip(signals, positions, strict=True):
        if i < first or i > last:
            continue
        if i < free_from:
            skipped["in_position"] += 1
            continue
        j = i + 1
        if j > last:
            skipped["no_next_bar"] += 1
            continue
        if intraday and session_codes[j] != session_codes[i]:
            skipped["next_bar_new_session"] += 1
            continue
        if o[j] <= signal.stop_loss:
            skipped["gap_below_stop"] += 1
            continue
        if o[j] >= signal.target:
            skipped["gap_above_target"] += 1
            continue

        equity_now = cash
        if config.sizing is SizingMode.RISK_LIMITS:
            assessment = assess_trade(
                TradeProposal.from_pattern(signal),
                AccountState(equity=equity_now),
                config.risk,
                config.costs.round_trip_per_share(signal.entry),
            )
            if not assessment.approved:
                failed = next(ch.name for ch in assessment.checks if not ch.passed)
                skipped[f"risk:{failed}"] += 1
                continue
            quantity = assessment.quantity
        else:
            quantity = config.fixed_shares
        entry_price = float(o[j]) * (1 + slip)
        quantity = min(quantity, math.floor(equity_now / entry_price))  # never leverage
        if quantity < 1:
            skipped["insufficient_capital"] += 1
            continue

        exit_limit = min(last, j + config.max_holding_bars - 1)
        if intraday and config.exit_at_session_end:
            exit_limit = min(exit_limit, int(session_last[j]))
        stop, target = signal.stop_loss, signal.target
        exit_k, exit_price, reason = exit_limit, float(c[exit_limit]) * (1 - slip), "time"
        for k in range(j, exit_limit + 1):
            if k > j and o[k] <= stop:
                exit_k, exit_price, reason = k, float(o[k]) * (1 - slip), "gap_stop"
                break
            if k > j and o[k] >= target:
                exit_k, exit_price, reason = k, float(o[k]), "gap_target"
                break
            if lo[k] <= stop:
                exit_k, exit_price, reason = k, stop * (1 - slip), "stop"
                break
            if h[k] >= target:
                exit_k, exit_price, reason = k, target, "target"
                break
        else:
            if exit_limit == last:
                reason = "period_end"
            elif intraday and config.exit_at_session_end and exit_limit == session_last[j]:
                reason = "session_end"

        entry_cost = config.costs.side_cost(quantity, entry_price)
        exit_cost = config.costs.side_cost(quantity, exit_price)
        gross = quantity * (exit_price - entry_price)
        net = gross - entry_cost - exit_cost
        planned_risk = quantity * (entry_price - stop)
        # Mark to market while the position is open.
        held = np.arange(j, exit_k)
        equity[held - first] = cash - entry_cost + quantity * (c[held] - entry_price)
        cash += net
        equity[exit_k - first] = cash
        in_market += exit_k - j + 1
        free_from = exit_k
        trades.append(
            Trade(
                symbol=symbol,
                strategy=config.strategy,
                timeframe=config.timeframe,
                signal_time=signal.detected_at,
                entry_time=index[j].to_pydatetime(),
                entry_price=entry_price,
                exit_time=index[exit_k].to_pydatetime(),
                exit_price=exit_price,
                exit_reason=reason,
                quantity=quantity,
                stop_loss=stop,
                target=target,
                gross_pnl=gross,
                costs=entry_cost + exit_cost,
                net_pnl=net,
                return_pct=net / (quantity * entry_price) * 100.0,
                r_multiple=net / planned_risk if planned_risk > 0 else 0.0,
                bars_held=exit_k - j + 1,
            )
        )

    # Bars with no open position carry the cash balance forward.
    curve = pd.Series(equity, index=index[first : last + 1])
    curve.iloc[0] = capital if math.isnan(curve.iloc[0]) else curve.iloc[0]
    curve = curve.ffill()
    buy_hold = (c[last] / o[first] - 1.0) * 100.0 if o[first] > 0 else None
    return _SleeveRun(trades, curve, skipped, in_market, last - first + 1, buy_hold)


# --- Metrics ------------------------------------------------------------------------


def _daily_returns(equity: pd.Series) -> pd.Series:
    daily = equity.groupby(pd.DatetimeIndex(equity.index).normalize()).last()
    return daily.pct_change().dropna()


def max_drawdown_pct(equity: pd.Series) -> float:
    """Largest peak-to-trough decline, in percent (0 for a never-falling curve)."""
    if equity.empty:
        return 0.0
    peak = equity.cummax()
    return float(((peak - equity) / peak).max() * 100.0)


def sharpe_sortino(
    equity: pd.Series, risk_free_rate: float = 0.0
) -> tuple[float | None, float | None]:
    """Annualized Sharpe and Sortino ratios from daily equity returns.

    ``Sharpe = mean(r - rf) / std(r) x sqrt(252)``;
    ``Sortino = mean(r - rf) / sqrt(mean(min(r - rf, 0)^2)) x sqrt(252)``.
    ``None`` with fewer than two daily returns or zero dispersion.
    """
    returns = _daily_returns(equity)
    if len(returns) < 2:
        return None, None
    excess = returns - risk_free_rate / TRADING_DAYS
    std = float(returns.std(ddof=1))
    sharpe = float(excess.mean() / std * math.sqrt(TRADING_DAYS)) if std > 0 else None
    downside = math.sqrt(float((excess.clip(upper=0.0) ** 2).mean()))
    sortino = float(excess.mean() / downside * math.sqrt(TRADING_DAYS)) if downside > 0 else None
    return sharpe, sortino


def compute_metrics(
    trades: Sequence[Trade],
    equity: pd.Series,
    capital: float,
    *,
    exposure_pct: float = 0.0,
    buy_and_hold_pct: float | None = None,
    risk_free_rate: float = 0.0,
) -> BacktestMetrics:
    """Summarize trades and the equity curve."""
    pnl = np.array([t.net_pnl for t in trades], dtype=float)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    n = len(trades)
    final = float(equity.iloc[-1]) if not equity.empty else capital
    sharpe, sortino = sharpe_sortino(equity, risk_free_rate)

    r_values = np.array([t.r_multiple for t in trades], dtype=float)

    def mean(values: np.ndarray) -> float | None:
        return float(values.mean()) if len(values) else None

    return BacktestMetrics(
        total_trades=n,
        winners=len(wins),
        losers=len(losses),
        win_rate=len(wins) / n if n else None,
        avg_winner=mean(wins),
        avg_loser=mean(losses),
        avg_return_pct=mean(np.array([t.return_pct for t in trades])),
        expectancy=mean(pnl),
        expectancy_r=mean(r_values),
        expectancy_r_stderr=(float(r_values.std(ddof=1) / math.sqrt(n)) if n >= 2 else None),
        profit_factor=float(wins.sum()) / -float(losses.sum()) if len(losses) else None,
        max_drawdown_pct=max_drawdown_pct(equity),
        sharpe=sharpe,
        sortino=sortino,
        cumulative_return_pct=(final / capital - 1.0) * 100.0,
        net_pnl=final - capital,
        total_costs=float(sum(t.costs for t in trades)),
        exposure_pct=exposure_pct,
        avg_bars_held=mean(np.array([t.bars_held for t in trades], dtype=float)),
        buy_and_hold_return_pct=buy_and_hold_pct,
    )


# --- Public API ---------------------------------------------------------------------


@dataclass(frozen=True)
class Detections:
    """Bars and every pattern detection for a set of symbols, computed once.

    Reused across strategies (and periods) that share the same timeframe and
    ``PatternConfig``; :func:`run_backtest` ignores it if either differs.
    """

    timeframe: BarSize
    patterns: PatternConfig
    bars: dict[str, pd.DataFrame]
    results: dict[str, list[PatternResult]]
    errors: dict[str, str]


def detect_all(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    timeframe: BarSize,
    patterns: PatternConfig | None = None,
) -> Detections:
    """Load bars and detect every pattern once per symbol."""
    cfg = patterns or PatternConfig()
    bars: dict[str, pd.DataFrame] = {}
    results: dict[str, list[PatternResult]] = {}
    errors: dict[str, str] = {}
    for symbol in dict.fromkeys(symbols):
        try:
            frame = provider.get_bars(symbol, timeframe)
            bars[symbol] = frame
            results[symbol] = detect_patterns(frame, symbol, timeframe, cfg)
        except DataError as exc:
            errors[symbol] = str(exc)
    return Detections(timeframe, cfg, bars, results, errors)


def run_backtest(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    config: BacktestConfig,
    detections: Detections | None = None,
) -> BacktestResult:
    """Backtest ``config.strategy`` on ``symbols`` with equal capital sleeves.

    Indicators warm up on data before ``config.start``; only signals and trades
    inside ``[start, end]`` count.

    Raises:
        ValueError: For an intraday-only strategy on daily bars.
    """
    if config.strategy in INTRADAY_ONLY and not config.timeframe.is_intraday:
        raise ValueError(f"{config.strategy.value} needs intraday bars")
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        raise ValueError("no symbols to backtest")
    sleeve_capital = config.starting_capital / len(symbols)
    runs: dict[str, _SleeveRun] = {}
    errors: dict[str, str] = {}
    reuse = (
        detections is not None
        and detections.timeframe is config.timeframe
        and detections.patterns == config.patterns
    )
    for symbol in symbols:
        try:
            if reuse and detections is not None and symbol in detections.bars:
                bars = detections.bars[symbol]
                signals = [r for r in detections.results[symbol] if r.pattern is config.strategy]
            elif reuse and detections is not None and symbol in detections.errors:
                raise DataError(detections.errors[symbol])
            else:
                bars = provider.get_bars(symbol, config.timeframe)
                signals = detect_patterns(
                    bars, symbol, config.timeframe, config.patterns, [config.strategy]
                )
            runs[symbol] = _simulate_sleeve(bars, signals, symbol, sleeve_capital, config)
        except DataError as exc:
            errors[symbol] = str(exc)
            logger.warning("backtest_symbol_skipped symbol=%s reason=%s", symbol, exc)

    if runs:
        curves = pd.concat({s: r.equity for s, r in runs.items()}, axis=1).sort_index()
        # Before a sleeve's first bar it holds its starting cash.
        portfolio = curves.ffill().fillna(sleeve_capital).sum(axis=1)
        # Sleeves that failed to load keep their cash.
        portfolio += sleeve_capital * len(errors)
    else:
        portfolio = pd.Series(dtype=float)
    trades = sorted(
        (t for r in runs.values() for t in r.trades), key=lambda t: (t.entry_time, t.symbol)
    )
    skipped: Counter[str] = Counter()
    for r in runs.values():
        skipped.update(r.skipped)
    total_bars = sum(r.total_bars for r in runs.values())
    in_market = sum(r.bars_in_market for r in runs.values())
    exposure = float(in_market) / float(total_bars) * 100.0 if total_bars else 0.0
    holds = [r.buy_and_hold_pct for r in runs.values() if r.buy_and_hold_pct is not None]
    metrics = compute_metrics(
        trades,
        portfolio,
        config.starting_capital,
        exposure_pct=exposure,
        buy_and_hold_pct=float(np.mean(holds)) if holds else None,
        risk_free_rate=config.risk_free_rate,
    )
    logger.info(
        "backtest_complete strategy=%s timeframe=%s symbols=%d trades=%d",
        config.strategy.value,
        config.timeframe.value,
        len(runs),
        len(trades),
    )
    return BacktestResult(
        config=config,
        symbols=tuple(runs),
        trades=tuple(trades),
        equity=portfolio,
        metrics=metrics,
        skipped=dict(skipped),
        errors=errors,
    )


def strategies_for(timeframe: BarSize) -> list[PatternName]:
    """Strategies that apply to a timeframe."""
    return [s for s in STRATEGIES if timeframe.is_intraday or s not in INTRADAY_ONLY]


def compare_strategies(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    base: BacktestConfig,
    strategies: Sequence[PatternName] | None = None,
) -> list[BacktestResult]:
    """Run every applicable strategy with otherwise identical settings."""
    chosen = list(strategies) if strategies is not None else strategies_for(base.timeframe)
    detections = detect_all(provider, symbols, base.timeframe, base.patterns)
    return [
        run_backtest(provider, symbols, base.model_copy(update={"strategy": s}), detections)
        for s in chosen
    ]
