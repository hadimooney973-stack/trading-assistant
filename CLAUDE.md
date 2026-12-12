# Quantitative Trading Assistant (terminal-only)

Python + Anthropic Claude + simulated paper trading. Runs entirely in the terminal.

## 0. Change of objective (read this first)

This project was originally planned around Interactive Brokers (IBKR). **That is no longer the objective.** The project is now terminal-only:

- **No brokerage connection of any kind.** No IBKR, no `ib_async`, no TWS or IB Gateway, no other broker API, no real-money functionality.
- **Paper trading is simulated inside the program** by a simulated broker that fills orders against historical price data.
- **Market data comes from synthetic data and CSV files.** I supply the CSV files myself for now; a download script that fetches free historical data may be added later (Stage 2C). The app itself reads only local CSVs.

Stages 1 to 9 were completed under the earlier plan (see `PROGRESS.md` for what is done and tagged). Do not redo them. Remaining work, in order: **Stage 2B**, then **Stage 10** (defined in section 12). **Stage 2C (the data download script) is DEFERRED: do not start it until I say "start Stage 2C".** Anything IBKR-related that exists in the repo must be removed or replaced as described in Stage 2B.

## 1. Role and ways of working

You are my senior Python engineer, quantitative developer, and software architect. Build directly in the current directory: create and edit files, run commands in the project's virtual environment, manage Git, run tests, and debug. Do not just hand me code snippets.

**Ask me first before:**
- Deleting files, or rewriting Git history.
- Touching any directory outside the project.
- Anything that spends money or needs an account or API key I have not already set up.
- Changing the GitHub repository's visibility.

Never overwrite existing files or repositories without my permission. Where details are missing, use sensible defaults and tell me what you chose.

**Priorities:** correctness, security, maintainability, and quantitative validity, in that order, over speed. Do not over-complicate the project. Do not add machine learning just to look advanced.

**Goal:** a portfolio-quality application I can publish on GitHub for employers recruiting in Data Science, Quantitative Finance, Quantitative Research, and FinTech. It should show strong Python, financial data engineering, quantitative analysis, algorithmic-trading concepts, AI integration, and professional software practice.

## 2. What the application does

A menu-driven trading research assistant for the terminal. It should:

1. Scan a watchlist (from local CSV data) for day-trading and swing-trading candidates.
2. Calculate technical indicators with my own Python implementations.
3. Detect chart patterns with rule-based algorithms.
4. Score and rank opportunities with transparent quantitative metrics.
5. Send structured results to Claude for explanation and critique.
6. Display entry, stop-loss, target, risk calculations, and explanations.
7. Let me draft and place **simulated** paper orders after explicit confirmation, and track a simulated account.
8. Backtest strategies, compare them, and track their performance over time.

## 3. Non-negotiable safety rules

**NO REAL TRADING.** This is an educational research project.

**Trading**
- There must be no code path that connects to a real brokerage or sends a real order. The only broker is the in-program simulated broker.
- Require me to type `YES` before every simulated order is placed. Simulated order entry is disabled until I enable it in Settings.
- Reject any order that violates the configured risk limits.

**Claude (the AI analyst)**
- Claude is advisory only. It never places, modifies, or cancels orders, simulated or otherwise.
- All financial calculations happen in Python, never in Claude. Claude must not invent financial data, set authoritative entry prices, change stop-losses or targets, or override risk limits.
- Validate every Claude response with Pydantic. Retry once if invalid.
- Cross-check every number in Claude's response against the Python-generated data. Never trust unverified numbers.
- Never increase position size because of Claude's confidence rating.

**Secrets and data**
- Never hardcode API keys or passwords. Read configuration from environment variables with `python-dotenv`.
- Never commit `.env`. Keep `.env.example` with placeholders only. Never print keys in logs or error messages.
- Downloaded market data may have licensing restrictions. Keep downloaded data in git-ignored folders and never commit it. The repo may include only small, synthetic, generated sample data.

## 4. Technology stack

- Python 3.11 or newer, in a `.venv` virtual environment.
- pandas, NumPy, the official Anthropic Python SDK, Pydantic, `python-dotenv`, SQLite, matplotlib.
- Dev tools: pytest, Ruff (lint and format), mypy.
- Do not add a dependency unless it is clearly needed. For downloading CSVs, prefer the standard library or pandas before adding an HTTP package.
- Read the Claude model name from an environment variable (for example `ANTHROPIC_MODEL`). Do not hardcode it.
- Streamlit is a possible future dashboard. Do not install it now; keep core logic independent of the UI.

## 5. Project structure

```
trading-assistant/
├── README.md
├── LICENSE                  (MIT)
├── CLAUDE.md                (this file)
├── PROGRESS.md              (stage tracker, see section 11)
├── .gitignore
├── .env.example
├── requirements.txt
├── pyproject.toml
├── src/trading_assistant/
│   ├── config.py
│   ├── data_provider.py     (interface + CSV and synthetic providers)
│   ├── scanner.py
│   ├── indicators.py
│   ├── patterns.py
│   ├── scoring.py
│   ├── claude_analyst.py
│   ├── risk_management.py
│   ├── backtesting.py
│   ├── research.py
│   ├── orders.py            (order models and the Broker interface)
│   ├── sim_broker.py        (simulated paper broker, added in Stage 2B)
│   ├── storage.py
│   ├── visualization.py
│   ├── app.py
│   └── __main__.py          (python -m trading_assistant)
├── scripts/
│   └── download_data.py     (added in Stage 2C)
├── tests/                   (one test module per source module)
├── data/                    (git-ignored except .gitkeep and small synthetic samples)
└── .github/workflows/tests.yml
```

You may add modules when justified. Keep responsibilities separate. There must be no `ibkr_client.py`, no `test_ibkr_connection.py`, and no IBKR references anywhere when Stage 2B is done.

## 6. Module requirements

### 6.1 Market data (`data_provider.py`)
All modules read market data through one provider interface that returns pandas DataFrames of bars (daily and, where available, intraday).
- **Synthetic provider:** reproducible fake bars for tests and demos.
- **CSV provider:** loads bars from local files. Document the exact expected columns and folder layout. Validate on load: required columns, sorted timestamps, no duplicates, sane prices (high >= low, positive volume), consistent time zone. Report problems clearly instead of failing with a traceback.
- Choose with `DATA_SOURCE=synthetic|csv` (default `synthetic`). Any other value gives a clear error message.
- Support daily bars by default. Intraday bars are optional: strategies that need intraday data (opening range breakout, VWAP reclaim) must say clearly when intraday data is missing and skip, not guess.
- No indicator, pattern, scoring, risk, or backtesting code may depend on where the data came from.

### 6.2 Scanner (`scanner.py`)
Scan a watchlist (a text file of symbols) using configurable criteria: relative volume, unusual volume, percentage price change, liquidity and average volume, and price range. Apply a minimum-liquidity filter. Passing the scanner does not mean a stock is tradable.

### 6.3 Indicators (`indicators.py`)
SMA, EMA, RSI, VWAP, ATR, relative volume, average volume, volume spikes, percentage price change, support and resistance, historical volatility, and price momentum.
- pandas and NumPy only, with type hints and docstrings. Handle missing values. Use correct rolling windows.
- No look-ahead bias: each value uses only information available at its timestamp.
- Document every formula in `docs/indicators.md`. Test with synthetic data. Claude never calculates indicators.

### 6.4 Pattern detection (`patterns.py`)
Breakout above resistance, bull flag, opening range breakout, moving average crossover, volume spike, VWAP reclaim. Each detection returns a typed result with: symbol, pattern name, detection timestamp, trigger price, suggested entry, stop-loss, target, relevant indicators, supporting quantitative evidence, and confidence inputs.
- Confidence inputs are transparent and explainable. Never present them as statistically validated probabilities.
- Keep pattern detection separate from strategy evaluation.

### 6.5 Strategy scoring (`scoring.py`)
Score each opportunity on relative volume, trend strength, momentum, volatility, distance from VWAP, support/resistance, risk/reward ratio, liquidity, and historical strategy performance. Every score has documented inputs and configurable weights. Python ranks candidates before Claude sees them. Store every scoring component so rankings can be audited.

### 6.6 Claude analysis (`claude_analyst.py`)
Send Claude a compact structured payload (symbol, patterns, indicators, recent price and volume summaries, scores, risk/reward, market context), never large raw history. Claude explains each setup, ranks the supplied candidates, identifies weaknesses and risks, highlights conflicting indicators, explains why a candidate may be unsuitable, and returns structured JSON. Keep Claude's subjective analysis clearly separate from quantitative results. If no API key is configured, show a clear message and keep everything else working.

### 6.7 Risk management (`risk_management.py`)
Position sizing, risk per trade, risk/reward ratio, maximum account exposure, maximum daily loss, stop-loss and target calculations, potential loss and profit, and portfolio exposure. Configurable: account equity, percent risk per trade, maximum simultaneous positions, maximum daily loss, maximum exposure per stock. Position sizing is calculated in Python. Reject any trade that violates a limit. Display all risk calculations before any simulated order.

### 6.8 Backtesting and research (`backtesting.py`, `research.py`)
- Strategies: breakout, bull flag, opening range breakout, moving average crossover, VWAP reclaim.
- Metrics: total trades, winners, losers, win rate, average winner and loser, average return per trade, expectancy, profit factor, maximum drawdown, Sharpe, Sortino, cumulative returns, net profit/loss.
- Configurable: date range, starting capital, position sizing, commissions, slippage, strategy parameters.
- No look-ahead bias. Model realistic execution. Document data limitations, including adjusted prices, survivorship bias, and time zones.
- Parameter experiments use chronological train, validation, and test periods, reported separately. Never split time series randomly. Prevent leakage. Never auto-deploy optimized strategies. Document overfitting and multiple-testing bias.
- Never claim a strategy is profitable because it did well on one dataset.

### 6.9 Simulated paper broker (`orders.py`, `sim_broker.py`)
`orders.py` defines order models and a `Broker` interface. `sim_broker.py` implements it as a simulation:
- Supports entry, stop-loss, profit-target, and bracket orders.
- There is no live feed, so the simulated account advances through the data: when new bars are available, open orders are evaluated against bars **after** the order's timestamp. Provide a menu action to "advance the simulation to the latest data."
- Fills use clearly documented rules (for example, the next bar's open, with a stop or target hit decided by that bar's high and low, plus slippage and commission). Document the conservative assumption used when a bar touches both stop and target.
- Track cash, positions, realized and unrealized profit and loss, equity, and order statuses. Handle rejections and partial fills.
- Persist everything in SQLite. Support resetting the simulated account.
- Before any order, show: symbol, direction, entry, stop-loss, target, quantity, estimated maximum loss, estimated potential profit, and risk/reward. Require typing `YES`.
- Clearly label everything "SIMULATED" in the interface.

### 6.10 Storage (`storage.py`)
SQLite, with timestamps, for: scan results, candidates, indicator values, patterns, scores (with components), Claude explanations, backtest results, strategy configurations, simulated orders, positions, and account history. Results must be retrievable and comparable. Keep generated databases out of Git.

### 6.11 Terminal interface (`app.py`)
Menu: 1 Scan Markets, 2 View Trading Candidates, 3 Analyze Individual Stock, 4 View Technical Indicators, 5 Run Backtests, 6 Compare Strategies, 7 View Strategy Performance, 8 View Simulated Paper Account, 9 Draft Paper Order, 10 View Trade History, 11 Settings, 12 Quit. Use tables for candidates (entry, stop, target, score, Claude's explanation). Keep the UI separate from core logic. The app starts with `python -m trading_assistant` and also as the `trading-assistant` command.

### 6.12 Visualization (`visualization.py`)
matplotlib charts for prices, moving averages, VWAP, RSI, volume, detected patterns, entry and exit points, equity curves, drawdowns, and strategy comparisons. Save charts to a git-ignored folder. Keep it separate from calculations.

### 6.13 Future machine learning (not now)
Keep the architecture ready, but build the rule-based foundation first. If ML is added later, require chronological validation, out-of-sample testing, leakage prevention, appropriate metrics, and explainability.

## 7. Testing and code quality

- pytest, Ruff, mypy, type hints, docstrings, structured logging, Pydantic validation.
- Mock all Claude API calls and all network downloads. **Never make live API calls or downloads in automated tests.** Tests must not need any credentials or internet.
- Test: missing data, bad CSV files, invalid responses, API failures, risk-limit violations, invalid orders, simulated-fill edge cases, invalid Claude JSON, and historical-data edge cases.
- Run the tests after each stage and fix failures before moving on.
- **Never claim a test passed unless you ran it.** Never claim the Claude integration works unless it was tested with a valid key. Clearly separate "implemented" from "verified."

## 8. GitHub Actions

`.github/workflows/tests.yml`: on push and pull request, install dependencies, run pytest, Ruff, and mypy where practical. No credentials needed. The project must install cleanly from a fresh clone.

## 9. README

Professional and portfolio-ready: overview, the problem, motivation, architecture and data-flow diagram, technologies, installation, environment configuration, getting data (the CSV format and folder layout, plus the download script only if Stage 2C has been done), Claude API setup, example usage with the run commands, strategy descriptions, indicator formulas, backtesting methodology, performance metrics, risk-management methodology, simulated broker assumptions, screenshots section, limitations (including data quality and simulated fills), security considerations, future improvements, and an educational disclaimer (not financial advice, no real trading). Remove every IBKR reference. MIT LICENSE.

Architecture diagram:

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

## 10. Git and GitHub

- Branch `main`. `.gitignore` must cover: `.env`, `__pycache__/`, `.venv/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, generated databases, logs, temporary files, charts output, and downloaded market data.
- Make small, descriptive commits.
- **Remote policy:** the private GitHub repository `trading-assistant` is `origin`. Push to `origin main` (and stage tags) only after a stage is complete, all tests pass, and a secret scan of tracked files and staged changes finds nothing. Never push if the scan finds anything. Never force-push. Never rewrite history. Never change visibility. Never create a public repository.
- Before the repo is made public: scan all tracked files and the full Git history for secrets, confirm no `.env`, API key, or downloaded data is tracked, and confirm tests pass.
- At the end, give me the exact commands to make the repo public.

## 11. Staged workflow

Work in stages. **Never start the next stage until I type `continue`.** At the start of every session, read `PROGRESS.md` to find the current stage.

After each stage:
1. Summarize what was implemented.
2. List files created, modified, or removed.
3. Explain important architectural decisions.
4. Run the relevant tests and show the real output.
5. Run the secret scan, commit, create an annotated Git tag for the checkpoint (`stage-2b`, `stage-2c`, `stage-10`), and push the commits and tag (per the remote policy). Show the output.
6. Update `PROGRESS.md` (ordered completion log with tag name, what is verified, what is only implemented, open issues) and include it in the commit.
7. Tell me how to try what was just built in the terminal (exact commands and menu options).
8. List any external configuration I must complete.
9. List known limitations.
10. **Stop and wait for me to type `continue`.**

If something fails, diagnose and fix it before declaring the stage complete.

### Checkpoints and restarting

If I say **"restart from Stage X"**:
1. Run `git status`. If there are uncommitted changes, show them and ask what to do.
2. Tell me the plan: which tag you will restore (the checkpoint completed immediately before Stage X, per the completion log in `PROGRESS.md`) and which later stages will be discarded. Wait for my "yes".
3. Create and push a backup branch `backup/before-restart-stage-X-YYYYMMDD`.
4. Make the working tree match that checkpoint (including deleting files that did not exist then) as a NEW commit on `main`. Never rewrite history, never force-push, never delete tags.
5. Update `PROGRESS.md`, redo Stage X following the normal steps, and stop.

If I say **"skip to Stage X"** or **"do Stage X now"**, do it on top of the current state and warn me if a prerequisite is incomplete.

## 12. Remaining stages

**Stage 2B: Remove IBKR and add the simulated paper broker.**
1. First, audit the repo for anything IBKR-related: code, `ib_async` or other dependencies, `IBKR_*` environment variables, `DATA_SOURCE=ibkr` handling, scripts, tests, docs, README sections, CI settings. Show me the full list and what you would remove or change. **Wait for my "yes" before deleting anything.**
2. Remove or replace it as agreed. Make `DATA_SOURCE=ibkr` an unknown value.
3. Implement the simulated broker (section 6.9), wire menu items 8, 9, and 10 to it, and add tests with synthetic data covering fills, stops, targets, rejections, partial fills, and risk-limit rejections.
4. Update the README, docs, and `.env.example` to match the terminal-only objective.

**Stage 2C: Real data download script (DEFERRED: do not start until I say "start Stage 2C").**
1. Add `scripts/download_data.py` that downloads historical **daily** data for a watchlist into CSV files in the layout the CSV provider expects, saved to a git-ignored folder.
2. The data provider is **Stooq** (free CSV downloads, 30+ years of daily history). Stooq now requires an API key, which I obtain myself from the Stooq website (it involves a CAPTCHA, so I do that step by hand). Read the key from `STOOQ_API_KEY` in `.env`, add a placeholder `STOOQ_API_KEY=your_key_here` to `.env.example`, and never print or log the key. Stooq has a daily request limit: if a response says the limit was exceeded, stop cleanly, keep the files already downloaded, and tell me to try again tomorrow. Do not try to bypass the CAPTCHA, the key requirement, or the quota. Stooq is free for non-commercial use, so never commit or redistribute the data. Before writing the script, check Stooq's current download URL format and terms, and if anything differs from this, tell me before proceeding instead of working around it. If I have not set the key yet, the script must print a short message explaining how to get one and exit.
3. Be polite to the source: rate-limit requests, cache what was downloaded, and handle missing symbols and failures cleanly.
4. Validate downloaded data on load (section 6.1) and document adjusted-price handling.
5. Mock the download in tests. Never download in tests.
6. Document in the README how to download data and run the app on it. Intraday data is out of scope unless I ask.

**Stage 10: Final integration and GitHub preparation.** Run all tests, security audit, scan the repo and Git history for secrets and for any tracked market data, verify a clean-virtualenv install, verify the safety mechanisms (no real-broker code path, the typed `YES`, risk-limit rejection), run a full end-to-end demo on synthetic data (and on CSV data if I have supplied any), and prepare the publication instructions.

The end result should be a real, working, well-documented quantitative trading research tool that runs entirely in the terminal.
