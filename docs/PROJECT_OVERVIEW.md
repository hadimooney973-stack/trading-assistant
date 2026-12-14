# Project overview

> **Educational research project. Not financial advice. No real trading:** the
> program never connects to a broker and never places a real order.

This page is for readers who have never seen the project: a recruiter, a
hiring manager or a classmate. It describes what exists in the repository
today. Every capability carries one of three labels:

| Label | Meaning |
|-------|---------|
| **Tested** | Covered by automated tests that run and pass. |
| **Implemented, not verified** | Built, but tested only with mocks or never run against the real service. |
| **Not supported** | Deliberately not part of the project. |

## 1. What this project is

A **terminal-only quantitative trading research assistant**, written in
Python. It scans a watchlist of stocks, computes technical indicators,
detects chart patterns with fixed rules, ranks the resulting trade setups
with a transparent score, and sizes each trade under risk limits. It also
backtests the strategies on historical data. Optionally, it asks the
**Anthropic Claude API** to explain and critique the top setups in plain
language.

Trades can be placed only with a **simulated paper broker** built into the
program. It fills orders against historical price bars and keeps a
simulated account. There is no brokerage connection of any kind, and no code
path that could send a real order.

## 2. How it works

```
DATA  (synthetic, your CSV files, or an imported Stooq snapshot)
  |
  v
SCAN ............ liquidity and activity filters on the watchlist      [Python]
  |
  v
INDICATORS ...... moving averages, RSI, ATR, VWAP, volume, ...          [Python]
  |
  v
PATTERNS ........ six rule-based setups with entry, stop and target     [Python]
  |
  v
SCORING ......... nine-component 0-100 score, ranked                    [Python]
  |
  v
RISK ............ position size and limit checks                        [Python]
  |
  v
CLAUDE .......... optional plain-language explanation and critique     [Claude]
  |
  v
RANKED CANDIDATES (terminal tables, charts)
  |
  +--> SIMULATED ORDER ... typed YES, simulated fills, SQLite account   [Python]
  |
  +--> BACKTEST .......... strategy tests with train/validation/test    [Python]
```

1. **Data.** Daily price bars (and, where available, 5-minute bars) are loaded
   and validated.
2. **Scan.** Symbols are filtered on price, average volume, dollar volume and
   relative volume.
3. **Indicators.** Each indicator is computed only from data available at
   that point in time (no look-ahead).
4. **Patterns.** Six rule-based detectors propose an entry, a stop-loss and a
   target.
5. **Scoring.** Every setup gets a score from nine documented components, and
   every component is stored so the ranking can be audited.
6. **Risk.** The position size is the smallest of four caps. A trade that
   breaks a limit is rejected.
7. **Claude** (optional) receives a compact summary of the top setups and
   returns an explanation and critique.
8. **Simulated order.** A bracket order (entry, stop, target) can be placed
   with the simulated broker after the user types `YES`.
9. **Backtest.** The same rules are replayed over history, with costs and
   chronological validation.

**Python versus Claude.** Every number (indicators, levels, scores, position
sizes, fills, profit and loss, backtest statistics) is calculated in plain
Python. Claude only **explains**. It does not calculate numbers, change
prices, stops, targets, scores or sizes, or place, modify or cancel orders. It
receives no tools, and its reply is accepted only if it is valid structured
JSON and every number in it matches the data Python sent. Otherwise the reply
is retried once and then discarded.

## 3. Where the data comes from

### 3.1 Synthetic data (demos and tests)

The default source. It generates reproducible, fake daily and 5-minute bars
for eight fictional tickers (ALPHA to HOTEL), using a random walk with fat
tails and occasional high-volume days. It needs no setup, and it is what the
automated tests use. By construction it contains **no real trading edge**.
Small sample CSV files generated from it are included in `data/sample/`.

### 3.2 CSV files you supply

Set `DATA_SOURCE=csv` and point `CSV_DATA_DIR` at a folder with one file per
symbol and bar size:

```
<CSV_DATA_DIR>/
├── XYZ_1d.csv        daily bars (needed for scanning)
├── XYZ_5min.csv      5-minute bars (optional)
└── watchlist.csv     optional: one "symbol" column
```

Columns are `timestamp,open,high,low,close,volume`. Header names are
case-insensitive, and the time column may also be called `date`, `datetime`
or `time`. Timestamps without a time zone are read as New York time. Rows
with missing or impossible values are dropped and logged when the files are
loaded; malformed files produce a clear error message. Full rules are in
[data.md](data.md).

### 3.3 The Stooq daily snapshot

`scripts/import_stooq.py` imports symbols you list from a one-time bulk
download of daily US stock and ETF bars from Stooq, which the user downloads
and unzips themselves (for example to `~/stooq-data/daily`). The importer
reads that folder without modifying it, makes no network requests, and writes
the app's CSV layout into the git-ignored folder `data/stooq/`. Facts about
this data:

- **Static.** The latest bar is 2026-12-11. Nothing updates it, and new bars
  should not be appended, because the old ones are adjusted.
- **Daily bars only.** There are no intraday or hourly bars.
- **Adjusted.** Prices appear adjusted for splits and dividends. This is an
  inference from the data; Stooq does not document it. Old prices therefore
  do not match historical quotes.
- **Survivorship bias.** Companies delisted before mid-2026 are missing. That,
  plus a hand-picked watchlist, biases backtest results **upward**. When the
  app runs on this data it prints "static adjusted snapshot to 2026-12-11;
  survivorship bias; not expected performance".
- **Licence.** The data is for non-commercial use. It is never committed to
  the repository or redistributed. The import folder is git-ignored, and the
  repository's secret scan fails if any market data is tracked.
- **Service ending.** Stooq has announced that it will end its free data
  service on 2027-01-01, according to its bulk-download page.

The importer copies prices and volumes exactly as written, refuses files with
any problem instead of repairing them, and by default skips symbols with
fewer than 2,500 daily bars (about ten years). Details are in
[data.md](data.md#importing-the-stooq-daily-snapshot).

### 3.4 What there is not

- **No live or real-time data.** Everything runs on stored bars. The simulated
  broker moves forward only when it is told to evaluate newer bars.
- **No intraday data from Stooq.** Two strategies, **opening range breakout**
  and **VWAP reclaim**, need 5-minute bars. They run on the synthetic data,
  which includes 5-minute bars, and on CSV folders where you supply
  `<SYMBOL>_5min.csv` files. On daily-only data (including the Stooq
  snapshot) they are skipped with a message, and backtesting them on daily
  bars is refused.

### 3.5 What is sent to the Claude API

Only if all three conditions hold:

- the user has configured their **own** Anthropic credentials (an API key in
  `.env`, or a sign-in with Anthropic's command-line tool);
- `ANTHROPIC_MODEL` is set;
- the user answers `y` to the prompt in menu 2 or 3.

It then sends a compact JSON summary of at most five top candidates. For each
candidate the summary contains:

- the symbol, pattern, bar size and signal time;
- the entry, stop, target and reward/risk;
- the total score and each component's score;
- the indicator values at the signal;
- a few derived percentages and the rule's evidence lines;
- a short recent summary: the latest close, 1-, 5- and 20-day changes, the
  20-day high and low, and latest and average volume.

**Raw data files and price history are never sent.**

## 4. Capabilities

### Menu (12 options)

| # | Option | What it does | Status |
|---|--------|--------------|--------|
| 1 | Scan Markets | Filters the watchlist on price, volume, dollar volume and relative volume; saves the scan | Tested |
| 2 | View Trading Candidates | Detects recent patterns, scores and ranks them with position sizes; optional Claude review | Tested (the Claude review part: Implemented, not verified) |
| 3 | Analyze Individual Stock | Every recent setup for one symbol: evidence, score breakdown, every risk calculation, chart; optional Claude review | Tested (Claude part: Implemented, not verified) |
| 4 | View Technical Indicators | Latest daily indicator values (and 5-minute values when intraday data exists), chart | Tested |
| 5 | Run Backtests | One strategy on the watchlist: metrics, exit reasons, recent trades, equity and drawdown chart | Tested |
| 6 | Compare Strategies | All strategies side by side, including results per chronological period; or a parameter experiment | Tested |
| 7 | View Strategy Performance | Stored backtest runs and their trades | Tested |
| 8 | View Simulated Paper Account | Cash, equity, profit and loss, positions, working orders; advance the simulation; reset the account | Tested |
| 9 | Draft Paper Order (simulated) | Bracket order from a stored candidate, with all risk figures; placed only after checks and a typed `YES` | Tested |
| 10 | View Trade History | Simulated orders, their status history and every simulated fill | Tested |
| 11 | Settings | Shows the configuration with secrets masked; switches simulated order entry on or off | Tested |
| 12 | Quit | Exits | Tested |

### Analysis

| Area | What exists (counted from the code) | Status |
|------|-------------------------------------|--------|
| Indicators | 15 functions: SMA, EMA, percentage change, momentum, RSI, true range, ATR, historical volatility, average volume, relative volume, time-of-day relative volume, volume spike, session VWAP, rolling support/resistance, confirmed swing highs and lows | Tested (hand-computed values, independent reference implementations, no-look-ahead checks) |
| Patterns | 6 rule-based detectors: breakout above resistance, bull flag, opening range breakout, moving-average crossover, volume spike, VWAP reclaim (opening range breakout and VWAP reclaim need 5-minute bars) | Tested |
| Scoring | 9 components: relative volume, trend strength, momentum, volatility, distance from VWAP, room to resistance, risk/reward, liquidity, historical (backtest) performance; configurable weights; unavailable inputs are excluded, not guessed | Tested |
| Claude analysis | Structured-output request, validation, numeric cross-check, one retry | Implemented, not verified: every test mocks the API, and no real API key has been used in this project |

### Risk and orders

| Area | What exists | Status |
|------|-------------|--------|
| Position sizing | Smallest of 4 caps: risk per trade, exposure per stock, total exposure, remaining daily-loss room | Tested |
| Risk checks | 5 hard rejections: daily loss limit reached, maximum open positions, symbol already held, reward/risk below minimum, size rounds to zero | Tested |
| Order safety | Simulated order entry off by default; any broker that is not the in-program simulation is refused (twice); risk re-check; typed `YES`; order prices in whole cents | Tested |
| Simulated broker | Market and limit entries, bracket stops and targets, partial fills capped at 10% of a bar's volume, commissions and slippage, fills in whole cents, cash, positions, realized and unrealized P&L, equity history, advance and reset, persisted in SQLite | Tested |
| Real brokerage connection or real orders | None | Not supported |
| Short selling, margin | None | Not supported |

### Backtesting and validation

| Area | What exists | Status |
|------|-------------|--------|
| Strategies | 6 (one per pattern); 4 on daily bars, all 6 when 5-minute bars exist | Tested |
| Execution model | Entry at the next bar's open, stop assumed first when a bar touches both stop and target, gap handling, time exits, commissions, slippage, fees | Tested |
| Metrics | 20: total trades, winners, losers, win rate, average winner, average loser, average return per trade, expectancy ($ and R), standard error of expectancy, profit factor, maximum drawdown, Sharpe, Sortino, cumulative return, net P&L, total costs, time in market, average bars held, buy-and-hold return | Tested |
| Validation | Chronological train / validation / test split (60/20/20), never shuffled; parameter grids selected on validation; the test period evaluated once; warnings for multiple testing, small samples (under 30 trades) and selection bias | Tested |

### Data, storage and output

| Area | What exists | Status |
|------|-------------|--------|
| Synthetic data | Reproducible daily and 5-minute bars | Tested |
| CSV data | Loader with validation and clear errors | Tested |
| Stooq snapshot importer | Imports listed symbols; exact copies; problems reported, never repaired | Tested with small fake files; also run by hand on a few real files (not part of the automated tests) |
| Storage | SQLite with 17 tables (scans, candidates, indicator values, score components, Claude analyses, backtests and trades, experiments, orders and their history, the simulated account, a schema-version table) | Tested |
| Charts | 3 kinds of PNG: price with indicators, patterns, levels and trades (plus volume and RSI panels); equity with drawdown; strategy comparison by period | Tested (files are produced; their appearance was checked by hand) |
| Live or real-time data; data downloads | None | Not supported |
| Web or graphical interface | Terminal only | Not supported |

## 5. Limitations and non-goals

- **Daily data only** from the Stooq snapshot; intraday strategies need your
  own 5-minute CSV files or the synthetic data.
- **Static data.** No live feed, and no updates to the Stooq snapshot.
- **Survivorship bias** in the snapshot, made worse by hand-picked
  watchlists. Results are biased upward.
- **Optimistic simulated fills.** At placement, orders fill against the
  latest available bar: a market order fills at that bar's close plus
  slippage. A real order would fill later, at an unknown price.
- **Long trades only.** No short selling, no margin.
- **No real broker** and no real orders. This is a non-goal, not a missing
  feature.
- **Research evidence, not proof.** Backtests and scores describe past data
  under stated assumptions; they do not show that a strategy will work. The
  synthetic data has no edge by design. The scoring curves and weights are
  judgement-based heuristics, not fitted or validated.
- **Overstated early costs.** Per-share commissions are overstated on deeply
  adjusted early history, where adjusted prices are very small.
- Additional limitations recorded in `PROGRESS.md`:
  - The scanner's dollar-volume filter averages the 20 bars before the latest
    bar; only the price filter uses the latest bar alone.
  - The scanner does not use time-of-day-adjusted intraday relative volume.
  - Scan criteria use built-in defaults and cannot yet be changed from the
    menu or `.env`.
  - There is no holiday calendar and no bid-ask spread data.
  - Simulated positions are held until their stop or target (no time exit).

## 6. How to run it

Installation, configuration and the run commands (`python -m trading_assistant`
or `trading-assistant`) are in the [README](../README.md#installation). It runs
immediately on synthetic data with no setup.

## 7. Status and verification (as of 2026-12-14)

**Verified by automated tests.** 409 tests pass locally, with no credentials
and no internet. GitHub Actions runs the same tests, plus linting (Ruff),
strict type checking (mypy) and a secret scan, on Python 3.11 and 3.12 for
every push. The tests cover:

- **calculations:** indicator values against hand-computed results and
  independent reference implementations, checks that no indicator, pattern
  or backtest uses future data, and pattern rules on hand-built price bars;
- **scoring, risk and orders:** scoring, risk sizing and every rejection, and
  the order safety rules;
- **simulated broker:** fills, partial fills, stops, targets, rejections and
  accounting;
- **backtesting:** execution and metrics, and the chronological validation;
- **data and storage:** storage, the CSV loader, the Stooq importer (on fake
  files) and chart generation;
- **menu:** every menu option end to end, with Claude mocked;
- **Claude handling:** validation and cross-checking of mocked replies.

**Not verified:**

- **A real call to the Claude API.** It has never been made in this project,
  so whether the live service accepts the request and returns answers that
  pass the cross-check is untested. `scripts/check_claude_analysis.py` makes
  one real, billed call once credentials are configured.
- **Real Stooq files.** The importer's handling of them was checked by hand on
  a small sample, not by automated tests (which never use real data).

Stage-by-stage details are in [PROGRESS.md](../PROGRESS.md).

## 8. Further reading

- [README](../README.md): installation, configuration, usage
- [Data](data.md): providers, CSV format, Stooq snapshot import
- [Indicators](indicators.md): formulas and look-ahead rules
- [Patterns and scoring](patterns_and_scoring.md)
- [Risk management](risk_management.md)
- [Backtesting and validation](backtesting.md)
- [Simulated paper trading](paper_trading.md)
- [Claude integration](claude_integration.md)
- [Storage and orders](storage_and_orders.md)
- [Future Interactive Brokers integration](FUTURE_IBKR_INTEGRATION.md):
  **roadmap only, not implemented and not tested**; nothing in the repository
  connects to a broker
