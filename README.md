# Trading Assistant

[![tests](https://github.com/hadimooney973-stack/trading-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/hadimooney973-stack/trading-assistant/actions/workflows/tests.yml)

> **NO REAL TRADING. A terminal-only educational research project. Nothing here is financial advice.**

A menu-driven quantitative trading research assistant for the terminal, in
Python. It scans a watchlist of local market data for trading candidates and
computes technical indicators with its own pandas/NumPy implementations. It
detects six chart patterns with rule-based algorithms, ranks setups with a
transparent scoring model, and sizes positions under strict risk limits.
Strategies are backtested with chronological train/validation/test validation.
Anthropic Claude explains and critiques the results without ever setting a
number. Orders can be placed with an in-program **simulated** paper broker;
there is no connection to any real brokerage.

![Daily price chart with moving averages, detected patterns, entry/stop/target, volume and RSI](docs/images/price_daily.png)

**What is this project?** A terminal-only research tool for studying trading
rules: Python does every calculation (indicators, patterns, scores, risk,
simulated fills, backtests), Claude optionally explains the results, and orders
are only ever simulated. For a plain-language description of what it does,
where its data comes from, and what is tested versus not, read the
[project overview](docs/PROJECT_OVERVIEW.md).

## Contents

- [The problem and motivation](#the-problem-and-motivation)
- [Features](#features)
- [Architecture](#architecture)
- [Technologies](#technologies)
- [Installation](#installation)
- [Configuration](#configuration)
- [Getting data](#getting-data)
- [Usage](#usage)
- [Methodology](#methodology)
- [Simulated broker assumptions](#simulated-broker-assumptions)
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
  position sizes, simulated fills and backtest statistics, each documented and
  unit-tested.
- **Every ranking is auditable**: each score component is stored with its raw
  input, sub-score and weight.
- **Claude is a critic, not a calculator**: it receives the computed data,
  must cite numbers by field, and is cross-checked. If it invents a number, its
  answer is rejected. *Status: implemented, not verified* (tested only with a
  mocked API; no real call has been made).
- **Strategies are judged out of sample**, with explicit warnings about
  multiple testing, small samples and overfitting.
- **Safety is enforced in code**: there is no brokerage code path at all,
  simulated order entry is off by default, and every simulated order needs a
  typed `YES`.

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
| 8 | View Simulated Paper Account | Cash, equity, P&L, positions and working orders; **advance** the simulation to the latest data, or **reset** the account |
| 9 | Draft Paper Order (simulated) | Bracket order from a stored candidate, with all risk figures; placed with the simulated broker only after the safety checks and `YES` |
| 10 | View Trade History | Simulated orders, their status history and every simulated fill |
| 11 | Settings | Current configuration with secrets masked; enable or disable simulated order entry |

## Architecture

```
LOCAL CSV DATA  (or synthetic data)
       |
       v
WATCHLIST SCANNER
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
CLAUDE ANALYSIS (explanations only)
       |
       v
RANKED TRADING CANDIDATES
       |
       v
TERMINAL INTERFACE
       |
       v
OPTIONAL SIMULATED PAPER ORDER
       |
       v
SIMULATED BROKER + SQLITE
```

| Module | Responsibility |
|--------|----------------|
| `config.py` | Environment-based settings (python-dotenv + Pydantic); secrets held as `SecretStr` |
| `data_provider.py` | `MarketDataProvider` interface, validation/cleaning, synthetic and CSV providers |
| `scanner.py` | Watchlist scan with end-of-day metrics and filters |
| `indicators.py` | SMA, EMA, RSI, VWAP, ATR, volume measures, support/resistance, volatility, momentum |
| `patterns.py` | Six rule-based pattern detectors with typed results and shared trade-level rules |
| `scoring.py` | Nine-component transparent scoring and ranking |
| `candidates.py` | Scan → detect → score pipeline (UI-free) |
| `claude_analyst.py` | Payload, structured-output call, Pydantic validation, numeric cross-check |
| `risk_management.py` | Position sizing, exposure and daily-loss limits, pre-trade checks |
| `backtesting.py` | Event-driven simulation, costs, metrics |
| `research.py` | Chronological splits, parameter experiments, overfitting warnings |
| `orders.py` | Order models, the `Broker` interface, and the guarded `OrderManager` |
| `sim_broker.py` | The simulated paper broker: fills against historical bars, account, persistence |
| `storage.py` | SQLite persistence for every result and the simulated account |
| `visualization.py` | matplotlib charts (no trading logic) |
| `app.py` | Terminal menu only; all logic lives in the modules above |

The UI is a thin layer over UI-free modules, so a Streamlit dashboard could
reuse everything. A test parses the imports of every source module and fails if
any of them imports a broker SDK or a networking library. The only network
access is the optional Claude analysis.

## Technologies

Python 3.11+, pandas, NumPy, Pydantic, python-dotenv, SQLite (`sqlite3`),
matplotlib and the official Anthropic Python SDK. Development uses pytest,
Ruff and mypy (strict), with GitHub Actions for CI.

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
| Data | `DATA_SOURCE` (`synthetic` or `csv`; anything else is an error), `CSV_DATA_DIR`, `WATCHLIST`, `SYNTHETIC_SEED` |
| Simulated trading | `PAPER_ORDERS_ENABLED` (default `false`; can also be toggled in Settings) |
| Claude | `ANTHROPIC_API_KEY` (optional with `ant auth login`), `ANTHROPIC_MODEL` |
| Risk | `ACCOUNT_EQUITY` (also the simulated account's starting cash), `RISK_PER_TRADE_PCT`, `MAX_OPEN_POSITIONS`, `MAX_DAILY_LOSS_PCT`, `MAX_POSITION_EXPOSURE_PCT`, `MAX_TOTAL_EXPOSURE_PCT`, `MIN_RISK_REWARD` |
| Output | `DATABASE_PATH`, `OUTPUT_DIR` (charts), `LOG_LEVEL`, `LOG_FILE` |

**Claude (implemented, not verified).** Sign in once with Anthropic's CLI (`ant auth login`) or set
`ANTHROPIC_API_KEY`, then set `ANTHROPIC_MODEL` (the example uses
`claude-opus-5-5`). Calls happen only when you answer `y` in menu 2 or 3,
because each call is billed. Without credentials, everything else keeps
working. Check the integration with one real call:
`python scripts/check_claude_analysis.py`. That call has not been made yet, so
the live integration is **implemented, not verified**.

## Getting data

The default `synthetic` source needs no setup: reproducible, fake bars for
eight fictional tickers. To use your own data, set `DATA_SOURCE=csv` and point
`CSV_DATA_DIR` at a folder with one file per symbol and bar size:

```
<CSV_DATA_DIR>/
├── ALPHA_1d.csv       daily bars (required for scanning)
├── ALPHA_5min.csv     5-minute bars (optional; intraday patterns are skipped without it)
└── watchlist.csv      optional: one "symbol" column; otherwise every symbol with a file
```

```csv
timestamp,open,high,low,close,volume
2026-11-23,557.16,564.49,538.59,558.0,7001972
```

- Header names are case-insensitive. The time column may be called
  `timestamp`, `datetime`, `date` or `time`.
- Timestamps without a timezone are read as New York time, and intraday
  timestamps mark the bar start.
- On load, rows with missing values, impossible prices (for example
  high < close) or negative volume are dropped and logged, and duplicate
  timestamps keep the last row.
- Malformed files are reported with a clear message, not a traceback.

`data/sample/` holds small synthetic sample files in this format. Full rules
are in [docs/data.md](docs/data.md). Keep downloaded market data in a
git-ignored folder (everything under `data/` except the samples is ignored),
because data vendors' licences usually forbid redistribution.

### Importing the Stooq daily snapshot

Stooq is ending its free data service on 2027-01-01, so nothing is downloaded
from it. Instead, the importer reads a bulk **daily** snapshot you downloaded
and unzipped yourself, read-only and with no network access, and converts only
the symbols you list:

```bash
python scripts/import_stooq.py --symbols AAPL,MSFT,KO,SPY       # or --symbols-file my_list.txt
DATA_SOURCE=csv CSV_DATA_DIR=data/stooq python -m trading_assistant
```

- **Where the files go:** `data/stooq/`, which is git-ignored. Each symbol gets a
  `<SYMBOL>_1d.csv` file, alongside `watchlist.csv` and `IMPORT_METADATA.json`.
- **Exact copy:** prices and volumes are copied exactly as written; nothing is
  rounded, repaired or dropped.
- **Bad and short files:** files with any problem are reported and not
  imported. Symbols with fewer than `--min-bars` bars (default 2,500, about ten
  years) are skipped and listed with their counts.
- **Adjusted prices:** prices appear split- and dividend-adjusted (an inference
  from the data). **Old prices will not match historical quotes**: for a stock
  with several splits, adjusted prices from the 1980s can be a small fraction
  of the quoted price at the time.
- **Do not append new bars** to imported files. The snapshot is static and
  adjusted as of 2026-12-11, and new raw bars would not share its adjustment.
- **Survivorship bias:** the snapshot omits companies delisted before mid-2026.
  That, **plus your own choice of watchlist, biases backtest results upward**.
  On this data the app prints "static adjusted snapshot to 2026-12-11;
  survivorship bias; not expected performance" at startup and on backtest
  results.
- **Licence:** Stooq data is for non-commercial use, so never commit or
  redistribute it. The secret scan fails if any market data is tracked.

Details: [docs/data.md](docs/data.md#importing-the-stooq-daily-snapshot).

## Usage

```text
$ python -m trading_assistant
==============================================================
  TRADING ASSISTANT v0.1.0  |  SIMULATED TRADING ONLY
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

- `11` → `ENABLE`, then `2`, then `9` → `1` → `market` → `YES`: rank the
  candidates and place a simulated bracket order for the best one. Every risk
  figure is shown before you confirm.
- `8`: see the simulated account. `A` advances the simulation to the latest
  data; `R` → `RESET` starts over.
- `10` → `1`: the order's status history and its simulated fills.
- `3` → `golf`: evidence, the nine-component score breakdown, risk checks and a chart.
- `6` → `1` → `1d`: compare every strategy across train, validation and test.

Charts are saved under `output/charts/`, and results and the simulated account
in `data/trading_assistant.db` (both git-ignored).

## Methodology

Each topic has a detailed document:

| Topic | Summary | Details |
|-------|---------|---------|
| Data | One provider interface; validation drops bad rows and never forward-fills prices | [docs/data.md](docs/data.md) |
| Indicators | Trailing windows only; NaN until a full window; formulas for all twelve indicators | [docs/indicators.md](docs/indicators.md) |
| Strategies | Breakout above resistance, bull flag, opening range breakout, EMA 9/21 crossover, volume spike, VWAP reclaim | [docs/patterns_and_scoring.md](docs/patterns_and_scoring.md) |
| Scoring | Nine documented 0–100 components with configurable weights; unavailable data excluded rather than guessed | [docs/patterns_and_scoring.md](docs/patterns_and_scoring.md) |
| Claude | Advisory only, schema-validated, numeric cross-check, one retry (implemented, not verified) | [docs/claude_integration.md](docs/claude_integration.md) |
| Risk | Size = min(risk budget, per-stock exposure, total exposure, daily-loss room); hard rejections | [docs/risk_management.md](docs/risk_management.md) |
| Backtesting | Next-bar-open entry, stop-first on ambiguous bars, commissions, slippage, fees | [docs/backtesting.md](docs/backtesting.md) |
| Validation | Chronological 60/20/20 split, select on validation, test once, multiple-testing warnings | [docs/backtesting.md](docs/backtesting.md) |
| Simulated broker | Fill rules, partial fills, accounting, safety rules, advance and reset | [docs/paper_trading.md](docs/paper_trading.md) |
| Storage | SQLite schema (version 2) and migration | [docs/storage_and_orders.md](docs/storage_and_orders.md) |
| Overview | What the project is, data sources, capabilities with test status, limitations | [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) |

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
(including the open risk of existing simulated positions) stay within
`MAX_DAILY_LOSS_PCT`. Trades are refused at the position limit, for symbols
already held, or below `MIN_RISK_REWARD`. Sizing uses the simulated account's
real state, and nothing here takes Claude's confidence as an input.

## Simulated broker assumptions

The simulated broker has no live feed. It fills orders against the historical
bars you have, and it moves forward only when you place an order or
**advance** the simulation (menu 8). After every evaluation it prints a line
like `Simulation evaluated through bars up to 2026-12-04 (1d).`

- **Fills use the latest available bar.** A **market entry fills at the latest
  close plus slippage**. A limit entry fills there only if that close is at or
  below the limit; otherwise it stays working until newer bars reach the limit.
  **This is optimistic**: a real order placed after that bar would fill at a
  later price the data does not contain.
- **Stops and targets are checked only on bars after the fill.** The bar that
  fills an entry is never used to test the stop or target.
- If one bar touches both stop and target, **the stop is assumed first**. Gaps
  fill at the open: worse for stops, better for targets. Stops pay slippage;
  targets are limit fills.
- **Partial fills.** A bar fills at most 10% of its volume, and the rest stays
  working.
- **Costs.** Every fill pays commission and fees (the backtester's cost model).
- **Whole cents.** Order levels (entry, stop, target) are rounded to whole cents
  before the risk check, and every simulated fill is a whole cent, rounded
  against the trader (buys up, sells down; a limit buy never exceeds its limit).
- Cash, positions, realized and unrealized P&L, equity history and every fill
  are stored in SQLite and survive restarts.
- No queue position, market impact, halts, shorting, margin or corporate
  actions; positions are held until the stop or target.

Details: [docs/paper_trading.md](docs/paper_trading.md).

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
pytest                                  # 410 tests; no credentials or internet needed
ruff check . && ruff format --check .   # lint and formatting
mypy                                    # strict type checking (src, tests, scripts)
python scripts/scan_secrets.py --history
```

- All Claude calls are mocked. Tests never touch the network and never write
  into the project directory (each runs in a temporary folder).
- The simulated broker is tested on hand-built bars with exact expected fills:
  market and limit fills, working orders, partial fills, stops, targets,
  stop-first, gaps, rejections, risk-limit refusals, persistence and reset.
- Quantitative tests include hand-computed values, independent loop-based
  reference implementations, truncation-invariance (no look-ahead) checks for
  indicators, patterns and backtests, and randomized risk-limit properties.
- GitHub Actions runs everything on Python 3.11 and 3.12 for every push and
  pull request.

## Project status

Built in stages; see [PROGRESS.md](PROGRESS.md) for the log, separating what is
**verified** from what is only **implemented**.

- Verified: data layer, indicators, patterns, scoring, risk, backtesting,
  research, storage, charts, the simulated broker, and the menu (with Claude
  mocked).
- Implemented, not verified: the Claude integration. It is tested only with a
  mocked API; no real call has been made (one real call via
  `scripts/check_claude_analysis.py` would verify it).
- Importer for a local Stooq daily snapshot (Stage 2C), verified on fake files
  in tests and on a few real symbols by hand.

## Limitations

- **Data.** The synthetic data is a random walk and shows no edge by
  construction. The imported Stooq snapshot is static (to 2026-12-11) and
  adjusted, so old prices don't match historical quotes, and it omits delisted
  companies (**survivorship bias**). That bias and your own watchlist choices
  push backtest results **upward**. Per-share commissions are overstated on
  deeply adjusted early history. For other CSV data, quality, adjustment and
  time zones are the supplier's responsibility. There is no holiday calendar
  and no bid-ask spread data.
- **Simulated fills.** Optimistic, as described above: fills use the latest
  available bar, and there is no market impact beyond a volume cap.
- **Backtests.** Bar data only: the intrabar order is unknown (the stop is
  assumed first). There are no partial fills or halts in backtests, and
  slippage is a constant. Past performance on one dataset does not make a
  strategy profitable.
- **Scoring.** The curves and weights are judgement-based heuristics, not
  fitted or validated. Scores are not probabilities.
- **Claude.** The cross-check verifies numbers, not reasoning. Analyses are
  subjective.
- **Scope.** Long trades only.

## Security

- **No real trading.** No brokerage code path exists. A test fails if any
  module imports a broker SDK or networking library, and `OrderManager` refuses
  any broker that is not the in-program simulation, before the confirmation
  prompt and again immediately before placing.
- Simulated order entry is off by default, and every simulated order needs a
  typed `YES` and a passing risk re-check.
- No secrets in code or Git. `.env` is git-ignored, `.env.example` holds
  placeholders only, and the API key is a `SecretStr` that never appears in
  output, logs or errors.
- `scripts/scan_secrets.py` checks tracked files, staged changes and the full
  history. It runs before every push and in CI.
- Claude has no tools and cannot reach the order code. Its numbers are never
  trusted without verification.
- Ticker symbols are validated against a strict pattern, which also prevents
  path traversal in the CSV provider.
- Generated databases, logs, charts and any downloaded market data are
  git-ignored.

## Future improvements

- Always compare against buy-and-hold on the same symbols, side by side in
  every report.
- Point-in-time data that includes delisted companies, to remove survivorship
  bias.
- Time-of-day-adjusted intraday scanning and short setups.
- A more conservative fill option for the simulated broker (next bar's open for
  market entries).
- Walk-forward analysis, Monte Carlo resampling of trades and multiple-testing
  corrections (for example a deflated Sharpe ratio).
- A Streamlit dashboard on top of the existing core modules.
- Optional machine-learning models, only with chronological validation,
  leakage controls and explainability.
- [Interactive Brokers integration roadmap](docs/FUTURE_IBKR_INTEGRATION.md): an untested roadmap only; today the project is terminal-only and every order is simulated.

## Disclaimer

This software is for **education and research only**. It is **not financial
advice**, makes no recommendation to buy or sell any security, and **cannot
place real trades**: all orders are simulated. Trading involves substantial
risk of loss. Backtested and simulated results have inherent limitations and do
not guarantee future performance. The authors accept no liability for any use
of this software.

## License

[MIT](LICENSE)
