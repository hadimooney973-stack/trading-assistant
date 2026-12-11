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

## Claude analysis (advisory only)

After ranking, menus 2 and 3 offer to send the top setups to Claude for a plain
explanation and critique: weaknesses, conflicting indicators, and reasons a
setup may be unsuitable. Claude receives no tools and cannot change any level,
score, rank or size. Responses must pass Pydantic validation and a numeric
cross-check against the Python data (one retry); otherwise they are rejected and
only Python's results are shown. Setup: sign in with `ant auth login` (or set
`ANTHROPIC_API_KEY`) and set `ANTHROPIC_MODEL` in `.env`. Details:
[docs/claude_integration.md](docs/claude_integration.md).

## Risk management

Position size is the smallest of four caps: risk per trade, exposure per stock,
total exposure, and remaining daily-loss room (counting the open risk of
existing positions). Trades are rejected at the daily loss limit, at the
position limit, for symbols already held, below the minimum reward/risk, or
when the size rounds to zero. All of it is computed in Python and shown before
any order. Details: [docs/risk_management.md](docs/risk_management.md).

## Backtesting and research

Each pattern can be backtested with next-bar-open entries, stop-first handling
of ambiguous bars, commissions, slippage and fees, and the same risk-based
sizing as the live tool. Metrics include win rate, expectancy (with standard
error), profit factor, maximum drawdown, Sharpe and Sortino. Strategies are
compared side by side and across chronological train/validation/test periods.
Parameter experiments select on validation, evaluate the test period once,
warn about multiple testing and small samples, and never change the live
configuration. Menus 5 and 6. Methodology and limitations:
[docs/backtesting.md](docs/backtesting.md).

## Storage and paper orders

Scans, candidates (with every indicator value and score component), Claude
analyses, backtests, experiments and orders are stored in SQLite
(`data/trading_assistant.db`, git-ignored). Menu 9 drafts a bracket order from
a stored candidate and shows every risk figure. Submission needs order entry
enabled, a connected IBKR **paper** account (`DU...`), a passing risk re-check,
a typed `YES`, and a second paper-account check immediately before sending.
Until Stage 2B there is no broker, so drafts are saved but never sent. Details:
[docs/storage_and_orders.md](docs/storage_and_orders.md).

## Development

```bash
pytest                          # tests (no IBKR or Anthropic credentials needed)
ruff check . && ruff format --check .
mypy
python scripts/scan_secrets.py  # secret scan of tracked and staged files
```

## License

MIT (license file added in Stage 9).
