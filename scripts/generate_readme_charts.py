"""Regenerate the example charts shown in the README (docs/images/*.png).

Usage (from the project root, virtual environment active):

    python scripts/generate_readme_charts.py

Uses the deterministic synthetic data, so the images change only when the code
does. The data is fake; the charts illustrate the tool, not a market.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from trading_assistant.backtesting import BacktestConfig, run_backtest, strategies_for
from trading_assistant.data_provider import BarSize, SyntheticDataProvider
from trading_assistant.patterns import PatternName, detect_patterns, recent_results
from trading_assistant.research import chronological_split, run_period
from trading_assistant.visualization import (
    plot_equity_curve,
    plot_price_chart,
    plot_strategy_comparison,
)

OUT = Path("docs/images")
CAVEAT = "Synthetic data"


def main() -> None:
    provider = SyntheticDataProvider()
    symbols = provider.list_symbols()
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        daily = provider.get_daily_bars("DELTA")
        patterns = [
            p
            for p in detect_patterns(daily, "DELTA", BarSize.DAY_1)
            if p.detected_at >= daily.index[-160]
        ]
        charts = {
            "price_daily.png": plot_price_chart(
                daily,
                "DELTA",
                BarSize.DAY_1,
                work,
                patterns=patterns,
                levels=patterns[-1],
                caveat=CAVEAT,
            ),
        }
        intraday = provider.get_intraday_bars("CHARLIE", BarSize.MIN_5)
        recent = recent_results(detect_patterns(intraday, "CHARLIE", BarSize.MIN_5), intraday, 156)
        charts["price_intraday.png"] = plot_price_chart(
            intraday,
            "CHARLIE",
            BarSize.MIN_5,
            work,
            patterns=recent,
            levels=recent[-1],
            caveat=CAVEAT,
        )
        result = run_backtest(provider, symbols, BacktestConfig(strategy=PatternName.MA_CROSSOVER))
        charts["equity_drawdown.png"] = plot_equity_curve(
            result, work, caveat=f"{CAVEAT}; past results do not predict returns"
        )
        periods = chronological_split(daily.index)
        by_period = {
            str(p.name): [
                run_period(provider, symbols, BacktestConfig(strategy=s), p)
                for s in strategies_for(BarSize.DAY_1)
            ]
            for p in periods
        }
        charts["strategy_comparison.png"] = plot_strategy_comparison(by_period, work, caveat=CAVEAT)
        for name, path in charts.items():
            shutil.copyfile(path, OUT / name)
            print(f"wrote {OUT / name}")


if __name__ == "__main__":
    main()
