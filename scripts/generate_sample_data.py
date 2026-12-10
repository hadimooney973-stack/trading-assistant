"""Export synthetic bars as sample CSV files for the CSV provider.

Usage (from the project root, virtual environment active):

    python scripts/generate_sample_data.py [--out data/sample] [--seed 42]

Writes ``<SYMBOL>_1d.csv`` and ``<SYMBOL>_5min.csv`` for a few synthetic symbols,
plus ``watchlist.csv``. The data is FAKE: it exists so the CSV code path can be
tried and tested without real market data.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from trading_assistant.data_provider import BarSize, SyntheticConfig, SyntheticDataProvider

SAMPLE_SYMBOLS = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO")
INTRADAY_SESSIONS = 10


def _write(bars: pd.DataFrame, path: Path, daily: bool) -> None:
    out = bars.copy()
    # Naive New York time, the documented CSV default.
    fmt = "%Y-%m-%d" if daily else "%Y-%m-%d %H:%M:%S"
    out.index = pd.Index(pd.DatetimeIndex(out.index).strftime(fmt), name="timestamp")
    out["volume"] = out["volume"].astype("int64")
    out.to_csv(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export synthetic sample CSV files.")
    parser.add_argument("--out", type=Path, default=Path("data/sample"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    provider = SyntheticDataProvider(SyntheticConfig(seed=args.seed))
    args.out.mkdir(parents=True, exist_ok=True)
    for symbol in SAMPLE_SYMBOLS:
        daily = provider.get_daily_bars(symbol)
        _write(daily, args.out / f"{symbol}_1d.csv", daily=True)
        intraday = provider.get_intraday_bars(symbol, BarSize.MIN_5)
        session_dates = pd.DatetimeIndex(intraday.index).normalize()
        sessions = session_dates.unique()[-INTRADAY_SESSIONS:]
        recent = intraday[session_dates.isin(sessions)]
        _write(recent, args.out / f"{symbol}_5min.csv", daily=False)
    pd.DataFrame({"symbol": SAMPLE_SYMBOLS}).to_csv(args.out / "watchlist.csv", index=False)
    print(f"Wrote sample data for {len(SAMPLE_SYMBOLS)} symbols to {args.out}")


if __name__ == "__main__":
    main()
