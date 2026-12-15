"""Tests for the backtester and research tools.

Execution rules are tested on hand-built bars with hand-placed signals, so every
fill, exit reason and cost has an exact expected value.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
import pytest

from trading_assistant import research
from trading_assistant.backtesting import (
    BacktestConfig,
    CostModel,
    SizingMode,
    Trade,
    _simulate_sleeve,
    compare_strategies,
    compute_metrics,
    detect_all,
    max_drawdown_pct,
    run_backtest,
    sharpe_sortino,
    strategies_for,
)
from trading_assistant.data_provider import (
    MARKET_TZ,
    BarSize,
    DataUnavailableError,
    MarketDataProvider,
    SyntheticConfig,
    SyntheticDataProvider,
)
from trading_assistant.patterns import PatternConfig, PatternName, PatternResult
from trading_assistant.research import (
    DEFAULT_GRIDS,
    Period,
    apply_params,
    chronological_split,
    combined_sessions,
    expand_grid,
    parameter_experiment,
)

NO_COSTS = CostModel(commission_per_share=0, min_commission=0, slippage_bps=0, other_cost_bps=0)
FIXED = BacktestConfig(
    strategy=PatternName.BREAKOUT, costs=NO_COSTS, sizing=SizingMode.FIXED_SHARES, fixed_shares=10
)


def bars(
    rows: Sequence[tuple[float, float, float, float]], start: str = "2026-01-05"
) -> pd.DataFrame:
    """Daily bars from (open, high, low, close) rows, volume 1000."""
    index = pd.bdate_range(start, periods=len(rows), tz=MARKET_TZ, name="timestamp")
    frame = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=index, dtype=float)
    frame["volume"] = 1000.0
    return frame


def signal(
    frame: pd.DataFrame, i: int, stop: float, target: float, entry: float | None = None
) -> PatternResult:
    ts = frame.index[i]
    return PatternResult(
        symbol="TEST",
        pattern=PatternName.BREAKOUT,
        timeframe=BarSize.DAY_1,
        detected_at=ts.to_pydatetime(),
        trigger_price=entry or float(frame["close"].iloc[i]),
        entry=entry or float(frame["close"].iloc[i]),
        stop_loss=stop,
        target=target,
    )


FLAT = (100.0, 101.0, 99.0, 100.0)


def sim(frame: pd.DataFrame, signals: list[PatternResult], config: BacktestConfig = FIXED) -> Any:
    return _simulate_sleeve(frame, signals, "TEST", 10_000.0, config)


# --- Execution rules -------------------------------------------------------------------


def test_entry_next_open_and_target_exit_without_slippage() -> None:
    frame = bars([FLAT, (100.5, 102, 100, 101), (101, 106, 100.5, 105)])
    cfg = FIXED.model_copy(
        update={
            "costs": CostModel(
                min_commission=0, commission_per_share=0, other_cost_bps=0, slippage_bps=10
            )
        }
    )
    run = sim(frame, [signal(frame, 0, 97, 105)], cfg)
    [t] = run.trades
    assert t.entry_time == frame.index[1].to_pydatetime()
    assert t.entry_price == pytest.approx(100.5 * 1.001)
    assert (t.exit_reason, t.exit_price) == ("target", 105.0)  # limit fill: no slippage
    assert t.net_pnl == pytest.approx(10 * (105 - 100.5 * 1.001))


def test_stop_exit_with_slippage_and_r_multiple() -> None:
    frame = bars([FLAT, (100, 100.5, 99.5, 100), (99.8, 100, 96, 97)])
    cfg = FIXED.model_copy(update={"costs": NO_COSTS.model_copy(update={"slippage_bps": 10})})
    [t] = sim(frame, [signal(frame, 0, 97, 106)], cfg).trades
    assert t.exit_reason == "stop"
    assert t.exit_price == pytest.approx(97 * 0.999)
    entry = 100 * 1.001
    assert t.r_multiple == pytest.approx((97 * 0.999 - entry) / (entry - 97))


def test_stop_assumed_first_when_both_touched() -> None:
    frame = bars([FLAT, (100, 100.5, 99.5, 100), (100, 110, 90, 100)])
    [t] = sim(frame, [signal(frame, 0, 97, 105)]).trades
    assert t.exit_reason == "stop" and t.exit_price == 97


def test_gap_through_stop_fills_at_worse_open() -> None:
    frame = bars([FLAT, (100, 100.5, 99.5, 100), (94, 95, 93, 94)])
    [t] = sim(frame, [signal(frame, 0, 97, 105)]).trades
    assert (t.exit_reason, t.exit_price) == ("gap_stop", 94.0)


def test_gap_through_target_fills_at_better_open() -> None:
    frame = bars([FLAT, (100, 100.5, 99.5, 100), (108, 109, 107, 108)])
    [t] = sim(frame, [signal(frame, 0, 97, 105)]).trades
    assert (t.exit_reason, t.exit_price) == ("gap_target", 108.0)


@pytest.mark.parametrize(
    ("next_open", "reason"), [(96.0, "gap_below_stop"), (106.0, "gap_above_target")]
)
def test_entry_gap_skips_trade(next_open: float, reason: str) -> None:
    frame = bars([FLAT, (next_open, next_open + 1, next_open - 1, next_open), FLAT])
    run = sim(frame, [signal(frame, 0, 97, 105)])
    assert run.trades == [] and run.skipped == {reason: 1}


def test_time_exit_after_max_holding_bars() -> None:
    frame = bars([FLAT] * 6)
    cfg = FIXED.model_copy(update={"max_holding_bars": 3})
    [t] = sim(frame, [signal(frame, 0, 90, 110)], cfg).trades
    assert t.exit_reason == "time" and t.bars_held == 3
    assert t.exit_time == frame.index[3].to_pydatetime()


def test_period_end_closes_position_and_ignores_later_signals() -> None:
    frame = bars([FLAT] * 8)
    cfg = FIXED.model_copy(update={"end": frame.index[3].date()})
    run = sim(frame, [signal(frame, 0, 90, 110), signal(frame, 5, 90, 110)], cfg)
    [t] = run.trades
    assert t.exit_reason == "period_end" and t.exit_time == frame.index[3].to_pydatetime()
    assert run.equity.index[-1] == frame.index[3]


def test_signals_while_in_position_and_on_last_bar_are_skipped() -> None:
    frame = bars([FLAT] * 5)
    run = sim(
        frame, [signal(frame, 0, 90, 110), signal(frame, 1, 90, 110), signal(frame, 4, 90, 110)]
    )
    assert len(run.trades) == 1
    assert run.skipped == {"in_position": 1, "no_next_bar": 1}


def test_intraday_session_rules() -> None:
    index = pd.DatetimeIndex(
        ["2026-01-05 15:50", "2026-01-05 15:55", "2026-01-06 09:30", "2026-01-06 09:35"]
    ).tz_localize(MARKET_TZ)
    frame = pd.DataFrame([FLAT] * 4, columns=["open", "high", "low", "close"], index=index)
    frame["volume"] = 1000.0
    cfg = FIXED.model_copy(update={"timeframe": BarSize.MIN_5})

    def intraday_signal(i: int) -> PatternResult:
        return signal(frame, i, 90, 110).model_copy(update={"timeframe": BarSize.MIN_5})

    run = sim(frame, [intraday_signal(0), intraday_signal(1)], cfg)
    [t] = run.trades
    assert t.exit_reason == "session_end" and t.exit_time == index[1].to_pydatetime()
    assert run.skipped == {"next_bar_new_session": 1}


# --- Sizing and costs ---------------------------------------------------------------------


def test_risk_limit_sizing_matches_risk_module() -> None:
    frame = bars([FLAT, FLAT, FLAT])
    cfg = BacktestConfig(strategy=PatternName.BREAKOUT, costs=NO_COSTS)
    [t] = sim(frame, [signal(frame, 0, 98, 104)], cfg).trades
    # Sleeve 10,000: 1% risk = 100 / 2 per share = 50; 20% exposure = 2,000 / 100 = 20.
    assert t.quantity == 20


def test_risk_rejection_is_counted() -> None:
    frame = bars([FLAT, FLAT, FLAT])
    cfg = BacktestConfig(strategy=PatternName.BREAKOUT, costs=NO_COSTS)
    run = sim(frame, [signal(frame, 0, 98, 101)], cfg)  # R/R 0.5 < 1.5
    assert run.trades == [] and run.skipped == {"risk:min_risk_reward": 1}


def test_no_leverage_and_insufficient_capital() -> None:
    frame = bars([FLAT, FLAT, FLAT])
    big = FIXED.model_copy(update={"fixed_shares": 1_000})
    [t] = sim(frame, [signal(frame, 0, 90, 110)], big).trades
    assert t.quantity == 100  # capped at 10,000 / 100
    pricey = bars([(20_000, 20_100, 19_900, 20_000)] * 3)
    run = sim(pricey, [signal(pricey, 0, 19_000, 21_000)])
    assert run.skipped == {"insufficient_capital": 1}


def test_cost_model() -> None:
    costs = CostModel()
    assert costs.side_cost(100, 50) == pytest.approx(1.0 + 0.5e-4 * 5_000)  # min commission
    assert costs.side_cost(1_000, 50) == pytest.approx(5.0 + 0.5e-4 * 50_000)
    frame = bars([FLAT, FLAT, (100, 106, 99.5, 105)])
    cfg = FIXED.model_copy(update={"costs": CostModel(slippage_bps=0)})
    [t] = sim(frame, [signal(frame, 0, 97, 105)], cfg).trades
    assert t.costs == pytest.approx(costs.side_cost(10, 100) + costs.side_cost(10, 105))
    assert t.net_pnl == pytest.approx(t.gross_pnl - t.costs)


# --- Equity and metrics ---------------------------------------------------------------------


def test_equity_curve_marks_to_market_and_ends_at_realized() -> None:
    frame = bars([FLAT, FLAT, (100, 101, 99, 102), (102, 106, 101, 105)])
    run = sim(frame, [signal(frame, 0, 97, 105)])
    curve = run.equity
    assert curve.iloc[0] == 10_000
    assert curve.iloc[2] == pytest.approx(10_000 + 10 * 2)  # open position marked at close
    assert curve.iloc[-1] == pytest.approx(10_000 + sum(t.net_pnl for t in run.trades))


def make_trade(pnl: float, r: float) -> Trade:
    now = datetime(2026, 1, 5)
    return Trade(
        symbol="T",
        strategy=PatternName.BREAKOUT,
        timeframe=BarSize.DAY_1,
        signal_time=now,
        entry_time=now,
        entry_price=100,
        exit_time=now,
        exit_price=100,
        exit_reason="x",
        quantity=1,
        stop_loss=99,
        target=102,
        gross_pnl=pnl,
        costs=0,
        net_pnl=pnl,
        return_pct=pnl,
        r_multiple=r,
        bars_held=1,
    )


def test_trade_metrics_known_values() -> None:
    trades = [make_trade(200, 2), make_trade(-100, -1), make_trade(-100, -1), make_trade(100, 1)]
    equity = pd.Series(
        [1000.0, 1200, 1100, 1000, 1100],
        index=pd.bdate_range("2026-01-05", periods=5, tz=MARKET_TZ),
    )
    m = compute_metrics(trades, equity, 1000.0)
    assert (m.total_trades, m.winners, m.losers) == (4, 2, 2)
    assert m.win_rate == 0.5
    assert m.avg_winner == 150 and m.avg_loser == -100
    assert m.expectancy == 25 and m.expectancy_r == 0.25
    assert m.expectancy_r_stderr == pytest.approx(np.std([2, -1, -1, 1], ddof=1) / 2)
    assert m.profit_factor == pytest.approx(1.5)
    assert m.max_drawdown_pct == pytest.approx(200 / 1200 * 100)
    assert m.cumulative_return_pct == pytest.approx(10.0)


def test_metrics_undefined_cases() -> None:
    equity = pd.Series([1000.0], index=pd.bdate_range("2026-01-05", periods=1, tz=MARKET_TZ))
    m = compute_metrics([], equity, 1000.0)
    assert m.win_rate is None and m.profit_factor is None and m.sharpe is None
    winners_only = compute_metrics([make_trade(10, 1)], equity, 1000.0)
    assert winners_only.profit_factor is None  # no losses: undefined, not infinite


def test_sharpe_sortino_against_manual_formula() -> None:
    returns = np.array([0.01, -0.02, 0.015, 0.005, -0.01])
    equity = pd.Series(
        1000 * np.cumprod(np.r_[1.0, 1 + returns]),
        index=pd.bdate_range("2026-01-05", periods=6, tz=MARKET_TZ),
    )
    sharpe, sortino = sharpe_sortino(equity)
    assert sharpe == pytest.approx(returns.mean() / returns.std(ddof=1) * math.sqrt(252))
    downside = math.sqrt(np.mean(np.minimum(returns, 0) ** 2))
    assert sortino == pytest.approx(returns.mean() / downside * math.sqrt(252))


def test_max_drawdown_never_falling_curve_is_zero() -> None:
    assert max_drawdown_pct(pd.Series([1.0, 2.0, 3.0])) == 0.0


# --- Full runs -------------------------------------------------------------------------------

PROVIDER = SyntheticDataProvider(SyntheticConfig(daily_history_days=300, intraday_sessions=8))
SYMBOLS = ["ALPHA", "BRAVO", "CHARLIE"]


def test_run_backtest_portfolio_consistency() -> None:
    result = run_backtest(PROVIDER, SYMBOLS, BacktestConfig(strategy=PatternName.MA_CROSSOVER))
    assert result.metrics.total_trades == len(result.trades) > 0
    assert result.equity.iloc[0] == pytest.approx(100_000, rel=1e-3)
    assert result.metrics.net_pnl == pytest.approx(sum(t.net_pnl for t in result.trades))
    for t in result.trades:
        assert t.entry_time > t.signal_time  # always the next bar
        assert t.quantity >= 1
    record = result.to_record()
    assert record["strategy"] == "ma_crossover" and "metrics" in record


def test_missing_symbol_keeps_its_cash() -> None:
    result = run_backtest(
        PROVIDER, ["ALPHA", "../bad"], BacktestConfig(strategy=PatternName.BREAKOUT)
    )
    assert "../bad" in result.errors
    assert result.metrics.net_pnl == pytest.approx(sum(t.net_pnl for t in result.trades))


def test_intraday_only_strategy_rejected_on_daily() -> None:
    with pytest.raises(ValueError, match="intraday"):
        run_backtest(PROVIDER, SYMBOLS, BacktestConfig(strategy=PatternName.VWAP_RECLAIM))


def test_compare_strategies_by_timeframe() -> None:
    assert PatternName.VWAP_RECLAIM not in strategies_for(BarSize.DAY_1)
    results = compare_strategies(
        PROVIDER, ["ALPHA"], BacktestConfig(strategy=PatternName.BREAKOUT, timeframe=BarSize.MIN_5)
    )
    assert [r.config.strategy for r in results] == strategies_for(BarSize.MIN_5)


def test_trades_unaffected_by_later_data() -> None:
    """Trades that closed before a cut are identical whether or not later bars exist."""
    cfg = BacktestConfig(strategy=PatternName.MA_CROSSOVER)
    full = run_backtest(PROVIDER, SYMBOLS, cfg)
    cut = date(2026, 6, 1)
    partial = run_backtest(PROVIDER, SYMBOLS, cfg.model_copy(update={"end": cut}))
    closed_before = [t for t in full.trades if t.exit_time.date() < cut]
    assert closed_before
    assert [t for t in partial.trades if t.exit_reason != "period_end"][
        : len(closed_before)
    ] == closed_before


# --- Research --------------------------------------------------------------------------------


def test_chronological_split_is_ordered_and_complete() -> None:
    index = PROVIDER.get_daily_bars("ALPHA").index
    train, val, test = chronological_split(index, 0.6, 0.2)
    assert train.start < train.end < val.start <= val.end < test.start <= test.end
    sessions = pd.DatetimeIndex(index).normalize().unique()
    assert train.start == sessions[0].date() and test.end == sessions[-1].date()
    in_train = sum(train.start <= d.date() <= train.end for d in sessions)
    assert in_train == int(len(sessions) * 0.6)
    with pytest.raises(ValueError):
        chronological_split(index, 0.8, 0.3)
    with pytest.raises(ValueError):
        Period(name="train", start=date(2026, 2, 1), end=date(2026, 1, 1))


class _StaggeredProvider(MarketDataProvider):
    """LATE's history starts halfway through EARLY's, like real listings."""

    def list_symbols(self) -> list[str]:
        return ["LATE", "EARLY", "NONE"]

    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        bars = PROVIDER.get_daily_bars("ALPHA")
        if symbol == "EARLY":
            return bars
        if symbol == "LATE":
            return bars.iloc[len(bars) // 2 :]
        raise DataUnavailableError(f"no data for {symbol}")


def test_periods_cover_every_symbols_history() -> None:
    """Regression: periods were cut from the first symbol only, so earlier history of
    other symbols fell outside every period while still counting in full results."""
    provider = _StaggeredProvider()
    symbols = provider.list_symbols()
    early = provider.get_bars("EARLY", BarSize.DAY_1).index
    sessions = combined_sessions(provider, symbols, BarSize.DAY_1)
    assert sessions.equals(pd.DatetimeIndex(early)) and sessions.is_monotonic_increasing
    train, _, test = chronological_split(sessions)
    assert train.start == early[0].date() and test.end == early[-1].date()
    # The old behaviour (first symbol only) would have started training later.
    late_only, _, _ = chronological_split(provider.get_bars(symbols[0], BarSize.DAY_1).index)
    assert late_only.start > train.start
    with pytest.raises(DataUnavailableError):
        combined_sessions(provider, ["NONE"], BarSize.DAY_1)


def test_apply_params_and_grid() -> None:
    base = BacktestConfig(strategy=PatternName.BREAKOUT)
    cfg = apply_params(
        base,
        {
            "patterns.reward_multiple": 3.0,
            "max_holding_bars": 5,
            "patterns.indicators.rsi_window": 7,
        },
    )
    assert cfg.patterns.reward_multiple == 3.0 and cfg.max_holding_bars == 5
    assert cfg.patterns.indicators.rsi_window == 7
    assert base.patterns.reward_multiple == 2.0  # base untouched
    with pytest.raises(ValueError, match="unknown parameter"):
        apply_params(base, {"patterns.nope": 1})
    with pytest.raises(ValueError, match="invalid parameter combination"):
        apply_params(base, {"patterns.ma_fast": 30, "patterns.ma_slow": 21})
    assert expand_grid({"a": [1, 2], "b": ["x"]}) == [{"a": 1, "b": "x"}, {"a": 2, "b": "x"}]


def test_parameter_experiment_evaluates_test_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, Any]] = []
    real = run_backtest

    def spy(
        provider: MarketDataProvider,
        symbols: Sequence[str],
        config: BacktestConfig,
        detections: Any = None,
    ) -> Any:
        calls.append((config.start, config.end))
        return real(provider, symbols, config, detections)

    monkeypatch.setattr("trading_assistant.research.run_backtest", spy)
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    grid = {"patterns.ma_fast": [5, 9, 30], "patterns.ma_slow": [21]}  # 30/21 is invalid
    report = parameter_experiment(
        PROVIDER,
        SYMBOLS,
        BacktestConfig(strategy=PatternName.MA_CROSSOVER),
        grid,
        periods,
        min_trades=3,
    )
    assert report.combinations_tried == 2 and report.invalid_combinations == 1
    test = periods[2]
    assert calls.count((test.start, test.end)) == (1 if report.selected else 0)
    assert any("multiple testing" in w for w in report.warnings)
    assert any("Nothing has been applied" in w for w in report.warnings)
    if report.selected is not None:
        best = max(t.score for t in report.trials if t.eligible and t.score is not None)
        assert report.selected.score == best


def test_period_runs_never_hold_past_period_end() -> None:
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    cfg = BacktestConfig(strategy=PatternName.MA_CROSSOVER)
    for period in periods:
        result = research.run_period(PROVIDER, SYMBOLS, cfg, period)
        for t in result.trades:
            assert period.start <= t.entry_time.date() and t.exit_time.date() <= period.end


def test_default_grids_are_valid() -> None:
    for strategy, grid in DEFAULT_GRIDS.items():
        base = BacktestConfig(strategy=strategy)
        valid = 0
        for params in expand_grid(grid):
            try:
                apply_params(base, params)
                valid += 1
            except ValueError:
                pass
        assert valid > 0, strategy


def test_unknown_symbol_data_error_type() -> None:
    with pytest.raises(DataUnavailableError):
        PROVIDER.get_daily_bars("../bad")


def test_experiment_warns_on_small_test_sample_and_selection_bias() -> None:
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    report = parameter_experiment(
        PROVIDER,
        SYMBOLS,
        BacktestConfig(strategy=PatternName.MA_CROSSOVER),
        {"patterns.ma_fast": [5, 9], "patterns.ma_slow": [21]},
        periods,
        min_trades=1,
    )
    assert report.test is not None and report.test.total_trades < research.SMALL_SAMPLE_TRADES
    joined = " ".join(report.warnings)
    assert "far too few" in joined
    assert "selection bias or overfitting" in joined  # test fell below validation


def test_experiment_warns_when_best_validation_is_not_positive() -> None:
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    # One share per trade with a 500 minimum commission per side: no single share moves
    # 1,000 here, so every trade loses and no combination can look profitable.
    punitive = CostModel(min_commission=500.0)
    report = parameter_experiment(
        PROVIDER,
        SYMBOLS,
        BacktestConfig(
            strategy=PatternName.MA_CROSSOVER,
            costs=punitive,
            sizing=SizingMode.FIXED_SHARES,
            fixed_shares=1,
        ),
        {"patterns.ma_fast": [5, 9], "patterns.ma_slow": [21]},
        periods,
        min_trades=1,
    )
    assert report.selected is not None and report.selected.score is not None
    assert report.selected.score <= 0
    assert any("no combination showed an edge" in w for w in report.warnings)


def test_reused_detections_give_identical_results() -> None:
    symbols = [*SYMBOLS, "../bad"]
    detections = detect_all(PROVIDER, symbols, BarSize.DAY_1)
    assert "../bad" in detections.errors
    for strategy in strategies_for(BarSize.DAY_1):
        cfg = BacktestConfig(strategy=strategy)
        fresh = run_backtest(PROVIDER, symbols, cfg)
        reused = run_backtest(PROVIDER, symbols, cfg, detections)
        assert reused.trades == fresh.trades
        assert reused.metrics == fresh.metrics
        assert reused.errors == fresh.errors


def test_mismatched_detections_are_ignored() -> None:
    detections = detect_all(PROVIDER, SYMBOLS, BarSize.DAY_1)
    changed = BacktestConfig(strategy=PatternName.MA_CROSSOVER).model_copy(
        update={"patterns": PatternConfig(ma_fast=5, ma_slow=50)}
    )
    assert (
        run_backtest(PROVIDER, SYMBOLS, changed, detections).trades
        == run_backtest(PROVIDER, SYMBOLS, changed).trades
    )
