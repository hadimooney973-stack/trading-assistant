# Trading Assistant

[![tests](https://github.com/hadimooney973-stack/trading-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/hadimooney973-stack/trading-assistant/actions/workflows/tests.yml)

> **PAPER TRADING ONLY. An educational research project. Nothing here is financial advice.**

A menu-driven quantitative trading research assistant in Python. It scans a
watchlist for day-trading candidates and computes technical indicators with
its own pandas/NumPy implementations. It detects six chart patterns with
rule-based algorithms, ranks setups with a transparent scoring model, and sizes
positions under strict risk limits. Strategies are backtested with
chronological train/validation/test validation. Anthropic Claude explains and
critiques the results without ever setting a number, and paper orders can be
drafted for an Interactive Brokers paper account.

![Daily price chart with moving averages, detected patterns, entry/stop/target, volume and RSI](docs/images/price_daily.png)

## Contents

- [The problem and motivation](#the-problem-and-motivation)
- [Features](#features)
- [Architecture](#architecture)
- [Technologies](#technologies)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Methodology](#methodology)
- [Screenshots](#screenshots)
- [Testing and quality](#testing-and-quality)
- [Project status](#project-status)
- [Limitations](#limitations)
- [Security](#security)
- [Future improvements](#future-improvements)
- [Disclaimer](#disclaimer)

## The problem and motivation

Retail day-trading tools tend to fail in one of two ways: opaque "signals" whose
logic you cannot audit, or charting tools that leave all the quantitative work
to intuition. Large language models add a third risk: confident prose with
invented numbers.

This project explores a disciplined alternative:

- **Every number comes from Python**: indicators, pattern levels, scores,
  position sizes and backtest statistics, each documented and unit-tested.
- **Every ranking is auditable**: each score component is stored with its raw
  input, sub-score and weight.
- **Claude is a critic, not a calculator**: it receives the computed data,
  must cite numbers by field, and is cross-checked. If it invents a number, its
  answer is rejected.
- **Strategies are judged out of sample**, with explicit warnings about
  multiple testing, small samples and overfitting.
- **Safety is enforced in code**: read-only by default, paper accounts only, a
  typed `YES` for every order.

## Features

| # | Menu item | What it does |
|---|-----------|--------------|
| 1 | Scan Markets | Watchlist scan: price, liquidity and activity filters, ranked by relative volume |
| 2 | View Trading Candidates | Scan, detect recent patterns, score and rank them with position sizes, then optionally ask for Claude's critique |
| 3 | Analyze Individual Stock | Every recent setup for one symbol: evidence, full score breakdown, every risk calculation, chart |
| 4 | View Technical Indicators | Daily and 5-minute indicator snapshot, chart |
| 5 | Run Backtests | One strategy on the watchlist: metrics, exit reasons, trades, equity and drawdown chart |
| 6 | Compare Strategies | All strategies side by side across train/validation/test periods, or a parameter experiment |
| 7 | View Strategy Performance | Stored backtests, comparable over time, with their trades |
| 8 | View Paper Trading Account | Paper account, exposure and open risk (requires IBKR) |
| 9 | Draft Paper Order | Bracket order from a stored candidate, with all risk figures; submission only after safety checks and `YES` |
| 10 | View Trade History | Paper orders and their status history |
| 11 | Settings | Current configuration with secrets masked |

## Architecture

```
IBKR MARKET DATA
       |
       v
MARKET SCANNER
       |
       v
HISTORICAL DATA
       |
       v
PYTHON QUANTITATIVE ENGINE
       |
       +----> INDICATORS
       +----> PATTERN DETECTION
       +----> STRATEGY SCORING
       +----> RISK MANAGEMENT
       |
       v
CLAUDE ANALYSIS
       |
       v
RANKED TRADING CANDIDATES
       |
       v
USER INTERFACE
       |
       v
OPTIONAL PAPER ORDER
       |
       v
INTERACTIVE BROKERS
```

Until Interactive Brokers is connected, market data comes from a CSV or a
reproducible synthetic provider behind the same interface.

| Module | Responsibility |
|--------|----------------|
| `config.py` | Environment-based settings (python-dotenv + Pydantic); paper-port and secret safety |
| `data_provider.py` | `MarketDataProvider` interface, validation/cleaning, synthetic and CSV providers |
| `scanner.py` | Watchlist scan with end-of-day metrics and filters |
| `indicators.py` | SMA, EMA, RSI, VWAP, ATR, volume measures, support/resistance, volatility, momentum |
| `patterns.py` | Six rule-based pattern detectors with typed results and shared trade-level rules |
| `scoring.py` | Ten-component transparent scoring and ranking |
| `candidates.py` | Scan → detect → score pipeline (UI-free) |
| `claude_analyst.py` | Payload, structured-output call, Pydantic validation, numeric cross-check |
| `risk_management.py` | Position sizing, exposure and daily-loss limits, pre-trade checks |
| `backtesting.py` | Event-driven simulation, costs, metrics |
| `research.py` | Chronological splits, parameter experiments, overfitting warnings |
| `orders.py` | `Broker` interface and guarded paper-order submission |
| `storage.py` | SQLite persistence for every result |
| `visualization.py` | matplotlib charts (no trading logic) |
| `app.py` | Terminal menu only; all logic lives in the modules above |

The core modules never import a broker library (a test parses their imports),
and the UI is a thin layer, so a Streamlit dashboard could reuse everything.

## Technologies

Python 3.11+, pandas, NumPy, Pydantic, python-dotenv, SQLite (`sqlite3`),
matplotlib, the official Anthropic Python SDK, `ib_async` (for the IBKR stage),
pytest, Ruff and mypy (strict), with GitHub Actions for CI.

## Installation

Requires Python 3.11 or newer.

```bash
git clone https://github.com/hadimooney973-stack/trading-assistant.git
cd trading-assistant
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"            # or: pip install -r requirements.txt && pip install -e . --no-deps
cp .env.example .env               # optional: the defaults run on synthetic data
```

Start the menu with either command:

```bash
python -m trading_assistant
trading-assistant
```

## Configuration

All settings come from environment variables (`.env` is loaded automatically
and is git-ignored). See `.env.example` for every option.

| Group | Variables |
|-------|-----------|
| Data | `DATA_SOURCE` (`synthetic`, `csv`, `ibkr`), `CSV_DATA_DIR`, `WATCHLIST`, `SYNTHETIC_SEED` |
| IBKR | `IBKR_HOST`, `IBKR_PORT` (7497 TWS / 4002 Gateway), `IBKR_CLIENT_ID`, `IBKR_ALLOW_CUSTOM_PAPER_PORT`, `IBKR_ENABLE_ORDERS` |
| Claude | `ANTHROPIC_API_KEY` (optional with `ant auth login`), `ANTHROPIC_MODEL` |
| Risk | `ACCOUNT_EQUITY`, `RISK_PER_TRADE_PCT`, `MAX_OPEN_POSITIONS`, `MAX_DAILY_LOSS_PCT`, `MAX_POSITION_EXPOSURE_PCT`, `MAX_TOTAL_EXPOSURE_PCT`, `MIN_RISK_REWARD` |
| Output | `DATABASE_PATH`, `OUTPUT_DIR` (charts), `LOG_LEVEL`, `LOG_FILE` |

**Market data.** The default `synthetic` source needs no setup. For your own
data, put `<SYMBOL>_1d.csv` / `<SYMBOL>_5min.csv` files in a folder and set
`DATA_SOURCE=csv` and `CSV_DATA_DIR`. Synthetic sample files are bundled in
`data/sample/`. The format is in [docs/data.md](docs/data.md).

**Interactive Brokers.** Paper trading only. The IBKR integration (live data,
scanner, account, order routing) is the deferred Stage 2B. When enabled it will
connect to TWS (port 7497) or IB Gateway (port 4002) with a paper account whose
ID starts with `DU`. Live ports (7496, 4001) are always rejected. Order entry
stays off unless `IBKR_ENABLE_ORDERS=true`.

**Claude.** Sign in once with Anthropic's CLI (`ant auth login`) or set
`ANTHROPIC_API_KEY`, then set `ANTHROPIC_MODEL` (the example uses
`claude-opus-5-5`). Calls happen only when you answer `y` in menu 2 or 3,
because each call is billed. Check the integration with one real call:
`python scripts/check_claude_analysis.py`.

## Usage

```text
$ python -m trading_assistant
==============================================================
  TRADING ASSISTANT v0.1.0  |  PAPER TRADING ONLY
  Educational research tool. Not financial advice.
==============================================================

MAIN MENU
   1. Scan Markets
   2. View Trading Candidates
   ...
Select an option: 2

TRADING CANDIDATES (source: synthetic; 8/8 symbols passed the liquidity scan)

#  Symbol   Pattern         TF   Signal bar  Ago   Entry    Stop  Target  EffR/R    Qty  Score
-  -------  ------------  ----  -----------  ---  ------  ------  ------  ------  -----  -----
1  DELTA    Breakout        1d   2026-12-02    2    9.99    9.41   11.16    2.00  1,715   77.3
2  CHARLIE  VWAP reclaim  5min  12-04 15:50    1  208.19  206.32  211.93    2.00     96   77.0
...
```

Typical sessions:

- `2` then `9` → `1`: rank candidates, then draft a paper order for the best
  one. All risk figures are shown and the draft is saved.
- `3` → `golf`: evidence, ten-component score breakdown, risk checks and a chart.
- `6` → `1` → `1d`: compare every strategy across train, validation and test.
- `6` → `2` → `1d` → `3`: a parameter experiment for the MA crossover.

Charts are saved under `output/charts/` and results in `data/trading_assistant.db`
(both git-ignored).

## Methodology

Each topic has a detailed document:

| Topic | Summary | Details |
|-------|---------|---------|
| Data | One provider interface; validation drops bad rows and never forward-fills prices | [docs/data.md](docs/data.md) |
| Indicators | Trailing windows only; NaN until a full window; formulas for all twelve indicators | [docs/indicators.md](docs/indicators.md) |
| Strategies | Breakout above resistance, bull flag, opening range breakout, EMA 9/21 crossover, volume spike, VWAP reclaim | [docs/patterns_and_scoring.md](docs/patterns_and_scoring.md) |
| Scoring | Ten documented 0–100 components with configurable weights; unavailable data excluded rather than guessed | [docs/patterns_and_scoring.md](docs/patterns_and_scoring.md) |
| Claude | Advisory only, schema-validated, numeric cross-check, one retry | [docs/claude_integration.md](docs/claude_integration.md) |
| Risk | Size = min(risk budget, per-stock exposure, total exposure, daily-loss room); hard rejections | [docs/risk_management.md](docs/risk_management.md) |
| Backtesting | Next-bar-open entry, stop-first on ambiguous bars, commissions, slippage, fees | [docs/backtesting.md](docs/backtesting.md) |
| Validation | Chronological 60/20/20 split, select on validation, test once, multiple-testing warnings | [docs/backtesting.md](docs/backtesting.md) |
| Storage and orders | SQLite schema; the seven order-safety rules | [docs/storage_and_orders.md](docs/storage_and_orders.md) |

**Indicator formulas (summary).**

- SMA = mean of the last n closes.
- EMA uses α = 2/(n+1), seeded with an SMA.
- RSI uses Wilder smoothing of gains and losses.
- ATR is a Wilder-smoothed true range.
- VWAP = Σ(typical price × volume) / Σvolume per session.
- Relative volume = volume ÷ the mean of the previous n bars (the current bar is excluded).
- Support/resistance = min/max of the previous n bars.
- Historical volatility = std(log returns) × √(periods per year).

Full definitions and look-ahead rules are in [docs/indicators.md](docs/indicators.md).

**Performance metrics.** Total trades, winners, losers, win rate, average
winner and loser, average return per trade, expectancy ($ and R, with standard
error), profit factor, maximum drawdown, Sharpe and Sortino (from daily
returns), cumulative return, net P&L, costs, time in market, and a buy-and-hold
benchmark.

**Risk management.** Each trade risks at most `RISK_PER_TRADE_PCT` of equity at
its stop, within per-stock and total exposure caps. Worst-case daily losses
(including the open risk of existing positions) stay within
`MAX_DAILY_LOSS_PCT`. Trades are refused at the position limit, for symbols
already held, or below `MIN_RISK_REWARD`. Nothing here takes Claude's
confidence as an input.

## Screenshots

Generated from the bundled synthetic data with `python scripts/generate_readme_charts.py`.

| Intraday (5-minute) with session VWAP and setup levels | Backtest equity and drawdown |
|---|---|
| ![Intraday chart](docs/images/price_intraday.png) | ![Equity and drawdown](docs/images/equity_drawdown.png) |

![Expectancy by strategy and period with standard-error bars](docs/images/strategy_comparison.png)

The last chart shows why out-of-sample validation matters. On random-walk
synthetic data, results swing between periods and sit within their standard
errors of zero. There is no real edge to find.

## Testing and quality

```bash
pytest                                  # 339 tests; no IBKR or Anthropic credentials needed
ruff check . && ruff format --check .   # lint and formatting
mypy                                    # strict type checking (src, tests, scripts)
python scripts/scan_secrets.py --history
```

- All Anthropic and broker interactions are mocked. Tests never touch the
  network, a real account or the project directory (each runs in a temporary
  folder).
- Quantitative tests include hand-computed values, independent loop-based
  reference implementations, truncation-invariance (no look-ahead) checks for
  indicators, patterns and backtests, and randomized risk-limit properties.
- GitHub Actions runs everything on Python 3.11 and 3.12 for every push and
  pull request.

## Project status

Built in stages; see [PROGRESS.md](PROGRESS.md) for the log, separating what is
**verified** from what is only **implemented**.

- Verified: data layer, indicators, patterns, scoring, risk, backtesting,
  research, storage, charts, and the menu (with mocked Claude and broker).
- Implemented, not yet verified live: the Claude integration needs credentials
  (one real call via `scripts/check_claude_analysis.py`), and paper-order
  submission is tested against a fake broker only.
- Deferred: the Interactive Brokers integration (Stage 2B).

## Limitations

- **Data.** The synthetic data is a random walk and shows no edge by
  construction. CSV quality is the user's responsibility. A fixed watchlist
  carries **survivorship bias**. No holiday calendar.
- **Backtests.** Bar data only: the intrabar order is unknown (the stop is
  assumed first). There are no partial fills, market impact or halts, and
  slippage is a constant. Past performance on one dataset does not make a
  strategy profitable.
- **Scoring.** The curves and weights are judgement-based heuristics, not
  fitted or validated. Scores are not probabilities.
- **Claude.** The cross-check verifies numbers, not reasoning. Analyses are
  subjective.
- **Scope.** Long trades only. No IBKR connection yet: the account is assumed
  flat at `ACCOUNT_EQUITY`, and there is no spread filter.

## Security

- No secrets in code or Git. `.env` is git-ignored, `.env.example` holds
  placeholders only, and the API key is a `SecretStr` that never appears in
  output, logs or errors.
- `scripts/scan_secrets.py` checks tracked files, staged changes and the full
  history. It runs before every push and in CI.
- Paper trading only. Live IBKR ports are always refused, account IDs must start
  with `DU`, order entry is off by default, and every order needs a typed `YES`
  plus a second paper-account check just before sending.
- Claude has no tools and cannot reach the order code. Its numbers are never
  trusted without verification.
- Ticker symbols are validated against a strict pattern, which also prevents
  path traversal in the CSV provider.
- Generated databases, logs and charts are git-ignored.

## Future improvements

- Interactive Brokers integration (Stage 2B): live data, scanner subscriptions,
  account state, spread filters and paper order routing.
- Time-of-day-adjusted intraday scanning and short setups.
- Walk-forward analysis, Monte Carlo resampling of trades and multiple-testing
  corrections (for example a deflated Sharpe ratio).
- A Streamlit dashboard on top of the existing core modules.
- Optional machine-learning models, only with chronological validation,
  leakage controls and explainability.

## Disclaimer

This software is for **education and research only**. It is **not financial
advice**, and it makes no recommendation to buy or sell any security. Trading
involves substantial risk of loss. Backtested and simulated results have
inherent limitations and do not guarantee future performance. Use paper trading
only. The authors accept no liability for any use of this software.

## License

[MIT](LICENSE)
