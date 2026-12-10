# Trading Assistant

> **PAPER TRADING ONLY. Educational research project. Not financial advice.**

A menu-driven quantitative trading research assistant in Python. It scans for
day-trading candidates, computes technical indicators and rule-based chart
patterns with its own implementations, scores setups with transparent metrics,
sizes positions under strict risk limits, and asks Anthropic Claude to explain
and critique the results. Interactive Brokers provides market data and paper
trading.

This README is a placeholder while the project is being built in stages; the
full documentation arrives in Stage 9. See [PROGRESS.md](PROGRESS.md) for status.

## Quick start

Requires Python 3.11 or newer.

```bash
git clone <your-repo-url> trading-assistant
cd trading-assistant
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # optional: the defaults run with synthetic data

python -m trading_assistant  # start the menu
# or
trading-assistant
```

## Market data

The app runs without a broker. Choose the source with `DATA_SOURCE` in `.env`:

- `synthetic` (default): reproducible fake bars, no setup needed.
- `csv`: your own files, `<SYMBOL>_1d.csv` / `<SYMBOL>_5min.csv` in `CSV_DATA_DIR`.
  Synthetic sample files are bundled in `data/sample/`.
- `ibkr`: Interactive Brokers paper account (Stage 2B, not available yet).

```bash
DATA_SOURCE=csv CSV_DATA_DIR=data/sample python -m trading_assistant
```

Formats, cleaning rules, the synthetic model and data limitations are in
[docs/data.md](docs/data.md).

## Indicators

SMA, EMA, RSI, VWAP, ATR, relative volume (including time-of-day), average
volume, volume spikes, percentage change, support/resistance (rolling and
confirmed swing levels), historical volatility and momentum, all implemented
in pandas/NumPy with look-ahead-safe trailing windows. Formulas:
[docs/indicators.md](docs/indicators.md). Menu option 4 shows them for a symbol.

## Patterns and scoring

Six rule-based long setups (breakout, bull flag, opening range breakout, moving
average crossover, volume spike, VWAP reclaim) with one shared, ATR-based
stop/target rule. Setups are ranked by a transparent ten-component score in
which every component's raw input, curve, weight and availability is stored and
shown. Menu option 2 ranks candidates across the watchlist; option 3 shows the
full breakdown for one symbol. Details:
[docs/patterns_and_scoring.md](docs/patterns_and_scoring.md).

## Development

```bash
pytest                          # tests (no IBKR or Anthropic credentials needed)
ruff check . && ruff format --check .
mypy
python scripts/scan_secrets.py  # secret scan of tracked and staged files
```

## License

MIT (license file added in Stage 9).
