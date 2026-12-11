"""Chart tests: files are real PNGs, inputs are validated, no global pyplot state."""

from __future__ import annotations

import ast
from pathlib import Path

import pandas as pd
import pytest

from trading_assistant import visualization as viz
from trading_assistant.backtesting import (
    BacktestConfig,
    BacktestResult,
    run_backtest,
    strategies_for,
)
from trading_assistant.data_provider import BarSize, SyntheticConfig, SyntheticDataProvider
from trading_assistant.patterns import PatternName, detect_patterns
from trading_assistant.research import chronological_split, run_period

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PROVIDER = SyntheticDataProvider(SyntheticConfig(daily_history_days=200, intraday_sessions=4))
SYMBOLS = ["ALPHA", "BRAVO"]


def assert_png(path: Path) -> None:
    assert path.exists() and path.suffix == ".png"
    assert path.read_bytes()[:8] == PNG_MAGIC
    assert path.stat().st_size > 10_000  # a real chart, not an empty canvas


def test_daily_price_chart_with_patterns_and_levels(tmp_path: Path) -> None:
    bars = PROVIDER.get_daily_bars("ALPHA")
    patterns = detect_patterns(bars, "ALPHA", BarSize.DAY_1)
    path = viz.plot_price_chart(
        bars,
        "ALPHA",
        BarSize.DAY_1,
        tmp_path,
        patterns=patterns,
        levels=patterns[-1],
        caveat="Synthetic data",
    )
    assert path.parent == tmp_path / "charts"
    assert path.name.startswith("ALPHA_1d_price_")
    assert_png(path)


def test_intraday_chart_with_trades(tmp_path: Path) -> None:
    config = BacktestConfig(strategy=PatternName.VWAP_RECLAIM, timeframe=BarSize.MIN_5)
    result = run_backtest(PROVIDER, ["ALPHA"], config)
    bars = PROVIDER.get_intraday_bars("ALPHA", BarSize.MIN_5)
    assert_png(
        viz.plot_price_chart(bars, "ALPHA", BarSize.MIN_5, tmp_path, trades=list(result.trades))
    )


def test_equity_curve_chart(tmp_path: Path) -> None:
    result = run_backtest(PROVIDER, SYMBOLS, BacktestConfig(strategy=PatternName.MA_CROSSOVER))
    assert_png(viz.plot_equity_curve(result, tmp_path, caveat="Synthetic data"))


def test_strategy_comparison_chart(tmp_path: Path) -> None:
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    by_period: dict[str, list[BacktestResult]] = {
        str(p.name): [
            run_period(PROVIDER, SYMBOLS, BacktestConfig(strategy=s), p)
            for s in strategies_for(BarSize.DAY_1)
        ]
        for p in periods
    }
    assert_png(viz.plot_strategy_comparison(by_period, tmp_path))


def test_drawdown_series_values() -> None:
    equity = pd.Series([100.0, 120.0, 90.0, 130.0, 117.0])
    assert viz.drawdown_series(equity).round(6).tolist() == [0.0, 0.0, -25.0, 0.0, -10.0]


def test_empty_inputs_rejected(tmp_path: Path) -> None:
    empty = PROVIDER.get_daily_bars("ALPHA").iloc[:0]
    with pytest.raises(ValueError, match="no bars"):
        viz.plot_price_chart(empty, "ALPHA", BarSize.DAY_1, tmp_path)
    with pytest.raises(ValueError, match="no strategies"):
        viz.plot_strategy_comparison({"train": [], "validation": [], "test": []}, tmp_path)


def test_unique_file_names(tmp_path: Path) -> None:
    bars = PROVIDER.get_daily_bars("BRAVO")
    first = viz.plot_price_chart(bars, "BRAVO", BarSize.DAY_1, tmp_path)
    second = viz.plot_price_chart(bars, "BRAVO", BarSize.DAY_1, tmp_path)
    assert first != second


def test_no_pyplot_global_state() -> None:
    source = Path(viz.__file__).read_text()
    imports = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in getattr(node, "names", [])
    }
    assert not any(name and "pyplot" in name for name in imports)


def test_palette_constants_are_fixed() -> None:
    # The validated categorical order must not drift silently.
    assert viz.SERIES == ("#257de0", "#f47230", "#00b894")
