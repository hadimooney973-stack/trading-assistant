"""Parameter research with chronological validation.

Workflow (see ``docs/backtesting.md``):

1. :func:`chronological_split` cuts the sessions into **train**, **validation**
   and **test** periods in time order. Data are never shuffled: shuffling a time
   series leaks the future into the past.
2. :func:`parameter_experiment` runs every grid combination on train and on
   validation. Each period is a separate backtest whose positions are closed at
   the period's last bar, so no trade spans two periods. Indicators warm up on
   earlier bars, which uses only past data.
3. The combination with the best **validation** metric (among those with
   enough trades) is selected. Train results are reported for context only;
   they are in-sample for every combination.
4. The **test** period is evaluated once, for the selected combination only.
   It is the only estimate not used in any decision.

Nothing here changes the live configuration. Results are a report; adopting a
parameter set is a deliberate human decision ("never auto-deploy").

Multiple testing: with N combinations, the best validation score is biased
upward even if no combination has any edge. The report states N and compares
the selected result with the median combination.
"""

from __future__ import annotations

import itertools
import logging
import statistics
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from trading_assistant.backtesting import (
    BacktestConfig,
    BacktestMetrics,
    BacktestResult,
    Detections,
    run_backtest,
)
from trading_assistant.data_provider import BarSize, DataUnavailableError, MarketDataProvider
from trading_assistant.patterns import PatternName

logger = logging.getLogger(__name__)

PeriodName = Literal["train", "validation", "test"]
#: Below this many trades a period's result is flagged as a small sample.
SMALL_SAMPLE_TRADES = 30
SelectionMetric = Literal["expectancy_r", "sharpe", "profit_factor", "cumulative_return_pct"]


class Period(BaseModel):
    """An inclusive date range."""

    model_config = ConfigDict(frozen=True)

    name: PeriodName
    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self) -> Period:
        if self.end < self.start:
            raise ValueError("period end precedes start")
        return self


def chronological_split(
    index: pd.Index, train: float = 0.6, validation: float = 0.2
) -> tuple[Period, Period, Period]:
    """Split the sessions in ``index`` into train/validation/test, in time order.

    Fractions apply to the number of distinct sessions; the rest is test. Each
    period gets at least one session, and periods never overlap.
    """
    if not (0 < train < 1 and 0 < validation < 1 and train + validation < 1):
        raise ValueError("fractions must be positive and sum to less than 1")
    sessions = pd.DatetimeIndex(index).normalize().unique().sort_values()
    n = len(sessions)
    if n < 3:
        raise ValueError("need at least three sessions to split")
    n_train = max(1, int(n * train))
    n_val = max(1, int(n * validation))
    if n_train + n_val >= n:
        n_val = max(1, n - n_train - 1)
    bounds = [(0, n_train - 1), (n_train, n_train + n_val - 1), (n_train + n_val, n - 1)]
    names: tuple[PeriodName, PeriodName, PeriodName] = ("train", "validation", "test")
    periods = [
        Period(name=name, start=sessions[a].date(), end=sessions[b].date())
        for name, (a, b) in zip(names, bounds, strict=True)
    ]
    return periods[0], periods[1], periods[2]


def combined_sessions(
    provider: MarketDataProvider, symbols: Sequence[str], bar_size: BarSize
) -> pd.DatetimeIndex:
    """All bar timestamps of every symbol, merged and sorted (symbols without data are skipped).

    Periods must be cut from this union, not from one symbol's history: symbols
    can start in different years, and bars before the first symbol's history
    would otherwise fall outside every period while still counting in
    full-history results.
    """
    indexes = []
    for symbol in symbols:
        try:
            indexes.append(pd.DatetimeIndex(provider.get_bars(symbol, bar_size).index))
        except DataUnavailableError:
            continue
    if not indexes:
        raise DataUnavailableError(f"no {bar_size.value} bars for any symbol")
    return pd.DatetimeIndex(indexes[0].append(indexes[1:]).unique()).sort_values()


def run_period(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    config: BacktestConfig,
    period: Period,
    detections: Detections | None = None,
) -> BacktestResult:
    """Backtest ``config`` restricted to one period (optionally reusing detections)."""
    return run_backtest(
        provider,
        symbols,
        config.model_copy(update={"start": period.start, "end": period.end}),
        detections,
    )


def apply_params(config: BacktestConfig, params: Mapping[str, Any]) -> BacktestConfig:
    """Return ``config`` with dotted-path overrides, e.g. ``patterns.reward_multiple``.

    The result is re-validated, so invalid combinations raise ``ValueError``.
    """
    data = config.model_dump()
    for path, value in params.items():
        target = data
        *parents, leaf = path.split(".")
        for key in parents:
            if key not in target or not isinstance(target[key], dict):
                raise ValueError(f"unknown parameter {path!r}")
            target = target[key]
        if leaf not in target:
            raise ValueError(f"unknown parameter {path!r}")
        target[leaf] = value
    try:
        return BacktestConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"invalid parameter combination: {exc.error_count()} error(s)") from None


def expand_grid(grid: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]]:
    """All combinations of a parameter grid, in a deterministic order."""
    keys = list(grid)
    return [dict(zip(keys, values, strict=True)) for values in itertools.product(*grid.values())]


class TrialResult(BaseModel):
    """Train and validation metrics of one parameter combination."""

    model_config = ConfigDict(frozen=True)

    params: dict[str, Any]
    train: BacktestMetrics
    validation: BacktestMetrics
    eligible: bool
    score: float | None


class ExperimentReport(BaseModel):
    """Outcome of a parameter experiment. Purely informational."""

    model_config = ConfigDict(frozen=True)

    strategy: PatternName
    periods: tuple[Period, Period, Period]
    selection_metric: SelectionMetric
    min_trades: int
    combinations_tried: int
    invalid_combinations: int
    trials: tuple[TrialResult, ...]
    selected: TrialResult | None
    test: BacktestMetrics | None
    median_validation_score: float | None
    warnings: tuple[str, ...]


def _metric(metrics: BacktestMetrics, name: SelectionMetric) -> float | None:
    value = getattr(metrics, name)
    return float(value) if value is not None else None


def parameter_experiment(
    provider: MarketDataProvider,
    symbols: Sequence[str],
    base: BacktestConfig,
    grid: Mapping[str, Sequence[Any]],
    periods: tuple[Period, Period, Period],
    selection_metric: SelectionMetric = "expectancy_r",
    min_trades: int = 10,
) -> ExperimentReport:
    """Grid search on train/validation; evaluate the selection once on test."""
    if min_trades < 1:
        raise ValueError("min_trades must be >= 1")
    train_p, val_p, test_p = periods
    trials: list[TrialResult] = []
    invalid = 0
    combos = expand_grid(grid)
    for params in combos:
        try:
            config = apply_params(base, params)
        except ValueError:
            invalid += 1
            continue
        train = run_period(provider, symbols, config, train_p).metrics
        val = run_period(provider, symbols, config, val_p).metrics
        eligible = train.total_trades >= min_trades and val.total_trades >= min_trades
        trials.append(
            TrialResult(
                params=params,
                train=train,
                validation=val,
                eligible=eligible,
                score=_metric(val, selection_metric),
            )
        )

    ranked = [t for t in trials if t.eligible and t.score is not None]
    selected = max(ranked, key=lambda t: t.score or 0.0) if ranked else None
    test = (
        run_period(provider, symbols, apply_params(base, selected.params), test_p).metrics
        if selected is not None
        else None
    )
    scores = [t.score for t in ranked if t.score is not None]
    median = statistics.median(scores) if scores else None

    warnings = [
        f"{len(trials)} combinations were evaluated on the same validation data; the best "
        "validation score is biased upward (multiple testing). Judge the test period.",
        "Train results are in-sample for every combination and are shown for context only.",
        "Nothing has been applied: adopting parameters is a manual decision.",
    ]
    if selected is None:
        warnings.append(f"no combination had at least {min_trades} trades in train and validation")
    elif selected.score is not None and selected.score <= 0:
        warnings.append(
            f"even the best validation {selection_metric} ({selected.score:+.3f}) is not "
            "positive: no combination showed an edge out of sample"
        )
    elif test is not None:
        if test.total_trades < SMALL_SAMPLE_TRADES:
            warnings.append(
                f"the test period has only {test.total_trades} trades (< {SMALL_SAMPLE_TRADES}); "
                "far too few to conclude anything"
            )
        if (
            test.expectancy_r is not None
            and test.expectancy_r_stderr is not None
            and abs(test.expectancy_r) < 2 * test.expectancy_r_stderr
        ):
            warnings.append(
                f"test expectancy {test.expectancy_r:+.3f}R is within two standard errors "
                f"(SE {test.expectancy_r_stderr:.3f}R) of zero: not distinguishable from no edge"
            )
        test_score = _metric(test, selection_metric)
        if test_score is not None and selected.score is not None and test_score < selected.score:
            warnings.append(
                f"test {selection_metric} ({test_score:.3f}) is below validation "
                f"({selected.score:.3f}): consistent with selection bias or overfitting"
            )
    logger.info(
        "experiment_complete strategy=%s combos=%d eligible=%d",
        base.strategy.value,
        len(trials),
        len(ranked),
    )
    return ExperimentReport(
        strategy=base.strategy,
        periods=periods,
        selection_metric=selection_metric,
        min_trades=min_trades,
        combinations_tried=len(trials),
        invalid_combinations=invalid,
        trials=tuple(trials),
        selected=selected,
        test=test,
        median_validation_score=median,
        warnings=tuple(warnings),
    )


#: Small default grids per strategy (the CLAUDE.md research dimensions).
DEFAULT_GRIDS: dict[PatternName, dict[str, list[Any]]] = {
    PatternName.BREAKOUT: {
        "patterns.breakout_min_relative_volume": [1.2, 1.5, 2.0],
        "patterns.reward_multiple": [1.5, 2.0, 3.0],
    },
    PatternName.BULL_FLAG: {
        "patterns.flag_pole_min_atr": [2.0, 3.0],
        "patterns.flag_max_retrace": [0.5, 0.62],
    },
    PatternName.OPENING_RANGE_BREAKOUT: {
        "patterns.orb_minutes": [5, 15, 30],
        "patterns.reward_multiple": [1.5, 2.0, 3.0],
    },
    PatternName.MA_CROSSOVER: {
        "patterns.ma_fast": [5, 9, 20],
        "patterns.ma_slow": [21, 50],
        "patterns.max_entry_rsi": [None, 70.0],
    },
    PatternName.VOLUME_SPIKE: {
        "patterns.indicators.volume_spike_threshold": [1.5, 2.0, 3.0],
        "patterns.min_stop_atr": [0.5, 1.0],
    },
    PatternName.VWAP_RECLAIM: {
        "patterns.vwap_min_bars_below": [2, 3, 5],
        "patterns.reward_multiple": [1.5, 2.0, 3.0],
    },
}
