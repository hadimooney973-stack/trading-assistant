# Quantitative Trading Assistant

Python + Interactive Brokers (paper trading) + Anthropic Claude

## 1. Role and ways of working

You are my senior Python engineer, quantitative developer, and software architect. Build this project directly in the current directory: create the files, install dependencies in a virtual environment, run commands, manage Git, run tests, and debug. Do not just hand me code snippets.

**Ask me first before:**
- Destructive operations (deleting files, rewriting Git history).
- Touching any directory outside the project.
- Anything that could affect a real financial account.
- Changing the GitHub repository's visibility.

**Before doing anything:** inspect the working directory. Never overwrite existing files or repositories without my permission. Where details are missing, use sensible defaults.

**Priorities:** correctness, security, maintainability, and quantitative validity, in that order, over speed. Do not over-complicate the project. Do not add machine learning just to look advanced.

**Goal:** a portfolio-quality application I can publish on GitHub for employers recruiting in Data Science, Quantitative Finance, Quantitative Research, and FinTech. It should show strong Python, financial data engineering, quantitative analysis, algorithmic-trading concepts, AI integration, and professional software practice.

## 2. What the application does

A menu-driven trading assistant that uses Interactive Brokers (IBKR) for market data and paper trading, and Anthropic Claude to explain and critique trading setups. It should:

1. Scan for day-trading candidates: through IBKR once connected, and from a CSV watchlist before that.
2. Retrieve intraday and daily historical data.
3. Calculate technical indicators with my own Python implementations.
4. Detect chart patterns with rule-based algorithms.
5. Score and rank opportunities with transparent quantitative metrics.
6. Send structured results to Claude for explanation and critique.
7. Display entry, stop-loss, target, risk calculations, and explanations.
8. Let me draft and optionally submit paper orders after explicit confirmation.
9. Backtest strategies and track their performance over time.

## 3. Non-negotiable safety rules

**PAPER TRADING ONLY.** This is an educational research project.

**Interactive Brokers**
- Use `ib_async`. Paper ports: TWS `7497`, IB Gateway `4002`.
- Verify the connected account ID starts with `DU`. If it does not, refuse to enable order execution.
- Default to read-only. Order entry is disabled by default.
- Never auto-connect to a live account. Live order submission is unsupported.
- An environment variable may allow a non-default *paper* port, but no override may ever enable live trading or skip the `DU` check before an order.
- Require me to type `YES` before every order submission, and re-verify paper-account status immediately before submitting.

**Claude (the AI analyst)**
- Claude is advisory only. It never submits, modifies, or cancels orders.
- All financial calculations happen in Python, never in Claude. Claude must not invent financial data, set authoritative entry prices, change stop-losses or targets, or override risk limits.
- Validate every Claude response with Pydantic. Retry once if invalid.
- Cross-check every number in Claude's response against the Python-generated data. Never trust unverified numbers.
- Never increase position size because of Claude's confidence rating.

**Secrets**
- Never hardcode API keys or passwords. Read configuration from environment variables with `python-dotenv`.
- Create `.gitignore` before the first commit. Never commit `.env`. Provide `.env.example` with placeholders only.
- Never print keys in logs or error messages.

## 4. Technology stack

- Python 3.11 or newer, in a `.venv` virtual environment.
- `ib_async`, pandas, NumPy, the official Anthropic Python SDK, Pydantic, `python-dotenv`, SQLite, matplotlib.
- Dev tools: pytest, Ruff (lint and format), mypy.
- Streamlit is a possible future dashboard. Do not install it now; just keep core logic independent of the UI so it can be added later.
- Use `pyproject.toml` for metadata, dependencies, and tool settings, plus `requirements.txt` for convenience. Avoid unnecessary dependencies.
- Read the Claude model name from an environment variable (for example `ANTHROPIC_MODEL`). Do not hardcode it.

## 5. Project structure

```
trading-assistant/
├── README.md
├── LICENSE                  (MIT)
├── CLAUDE.md                (this file)
├── PROGRESS.md              (stage tracker, see section 14)
├── .gitignore
├── .env.example
├── requirements.txt
├── pyproject.toml
├── src/trading_assistant/
│   ├── __init__.py
│   ├── config.py
│   ├── data_provider.py     (market-data interface + CSV and synthetic providers)
│   ├── ibkr_client.py       (added in Stage 2B, when I am ready for IBKR)
│   ├── scanner.py
│   ├── indicators.py
│   ├── patterns.py
│   ├── scoring.py           (quantitative strategy evaluation)
│   ├── claude_analyst.py
│   ├── risk_management.py
│   ├── backtesting.py
│   ├── research.py          (parameter experiments and validation)
│   ├── orders.py
│   ├── storage.py
│   ├── visualization.py
│   ├── app.py
│   └── __main__.py          (enables: python -m trading_assistant)
├── tests/
│   ├── test_config.py
│   ├── test_indicators.py
│   ├── test_patterns.py
│   ├── test_scoring.py
│   ├── test_risk_management.py
│   ├── test_backtesting.py
│   ├── test_claude_analyst.py
│   └── test_orders.py
├── scripts/test_ibkr_connection.py
├── data/.gitkeep
└── .github/workflows/tests.yml
```

You may add modules when justified. Keep responsibilities clearly separated.

## 6. Module requirements

### 6.0 Market data providers (`data_provider.py`)
**I will connect Interactive Brokers later, so the project must work without it first.** All modules read market data through one provider interface that returns pandas DataFrames of bars (intraday and daily). Implement:
- A **CSV provider** that loads bars from files I supply (document the expected columns).
- A **synthetic provider** that generates reproducible fake bars for tests and demos.
- The **IBKR provider** later, in Stage 2B, behind the same interface.

Choose the provider with an environment variable, `DATA_SOURCE=synthetic|csv|ibkr` (default `synthetic`, so the app runs immediately after install with no setup). Selecting `ibkr` before Stage 2B is done must give a clear "not available yet" message, not a crash.

**Running the app:** the menu must start with `python -m trading_assistant` from the project root (with the virtual environment active). Also register a `trading-assistant` console command in `pyproject.toml`. Put these commands in the README and show them in your Stage 1 and Stage 8 summaries.

No indicator, pattern, scoring, risk, or backtesting code may import IBKR. Until Stage 2B is done, the scanner works on a watchlist of symbols from CSV data, and menu items that need a broker (8 and 9) show a clear "IBKR not connected" message instead of failing.

### 6.1 IBKR client and scanner (built in Stage 2B)
- Support TWS and IB Gateway. Read host, port, and client ID from environment variables.
- Handle connection failures, disconnections, pacing limits, missing historical data, and timeouts. Avoid duplicate requests. Log important connection events.
- Scanner uses `reqScannerSubscription` with configurable criteria: relative volume, unusual volume, percentage price change, liquidity, average daily volume, bid-ask spread, and price range.
- Retrieve intraday bars, daily bars, recent volume, and relevant market data for candidates.
- Scanner results do not guarantee tradability. Filter them.
- `scripts/test_ibkr_connection.py` must check: connectivity, paper-account verification, historical data retrieval, and scanner functionality.

### 6.2 Indicators (`indicators.py`)
SMA, EMA, RSI, VWAP, ATR, relative volume, average volume, volume spikes, percentage price change, support and resistance, historical volatility, and price momentum.

- Implement with pandas and NumPy only. Include type hints and docstrings.
- Handle missing values. Use correct rolling windows.
- Avoid look-ahead bias: each value uses only information available at its timestamp.
- Document every formula in `docs/indicators.md`.
- Test with synthetic market data. Claude never calculates indicators.

### 6.3 Pattern detection (`patterns.py`)
Breakout above resistance, bull flag, opening range breakout, moving average crossover, volume spike, VWAP reclaim.

Each detection returns a typed result with: symbol, pattern name, detection timestamp, trigger price, suggested entry, stop-loss, target, relevant indicators, supporting quantitative evidence, and confidence inputs.

- Confidence inputs must be transparent and explainable. Never present them as statistically validated probabilities.
- Keep pattern detection separate from strategy evaluation.

### 6.4 Strategy scoring (`scoring.py`)
Score each opportunity on: relative volume, trend strength, momentum, volatility, distance from VWAP, support/resistance, risk/reward ratio, liquidity, spread, and historical strategy performance.

- Every score has documented inputs and configurable weights.
- Python ranks candidates before Claude sees them. Claude never determines the score.
- Store each scoring component so rankings can be audited.

### 6.5 Claude analysis (`claude_analyst.py`)
Send Claude a compact structured payload: symbol, detected patterns, indicators, recent price and volume summaries, quantitative scores, risk/reward calculations, and market context. Do not send large amounts of raw history.

Claude should: explain each setup, rank the supplied candidates, identify weaknesses and risks, highlight conflicting indicators, explain why a candidate may be unsuitable, and return structured JSON. Keep Claude's subjective analysis clearly separate from quantitative results.

### 6.6 Risk management (`risk_management.py`)
Position sizing, risk per trade, risk/reward ratio, maximum account exposure, maximum daily loss, stop-loss and target calculations, potential loss and profit, and portfolio exposure.

- Configurable: account equity, percent risk per trade, maximum simultaneous positions, maximum daily loss, maximum exposure per stock.
- Position sizing is calculated in Python. Reject any trade that violates a limit.
- Display all risk calculations before allowing a paper order.

### 6.7 Backtesting (`backtesting.py`)
Strategies: breakout, bull flag, opening range breakout, moving average crossover, VWAP reclaim. Allow backtesting each one and comparing them.

- Metrics: total trades, winners, losers, win rate, average winner, average loser, average return per trade, expectancy, profit factor, maximum drawdown, Sharpe ratio, Sortino ratio, cumulative returns, net profit/loss.
- Configurable: date range, starting capital, position sizing, commissions, slippage, other transaction costs, and strategy parameters.
- Prevent look-ahead bias (signals never use future candles). Model realistic execution. Avoid survivorship bias where possible. Document data limitations.
- Store results so configurations can be compared in tables and charts.
- Never claim a strategy is profitable because it did well on one dataset. Document overfitting and out-of-sample validation.

### 6.8 Research and validation (`research.py`)
Experiment with parameters (RSI thresholds, moving-average periods, volume-spike thresholds, breakout confirmation, stop-loss distance, risk/reward ratio) and compare combinations.

- Split data chronologically into train, validation, and test periods. Never split time series randomly.
- Prevent data leakage. Report performance separately for each period.
- Never auto-deploy an optimized strategy. Document overfitting and multiple-testing bias.

### 6.9 Paper orders (`orders.py`)
Build orders against a `Broker` interface with a fake implementation for tests. The real IBKR implementation arrives in Stage 2B. Support entry, stop-loss, profit-target, and bracket orders. Before submission, display: symbol, direction, entry, stop-loss, target, quantity, estimated maximum loss, estimated potential profit, and risk/reward ratio. Track order status. Handle rejections and partial fills safely.

### 6.10 Storage (`storage.py`)
SQLite, with timestamps, for: scan results, candidates, indicator values, detected patterns, scores (with components), Claude explanations, backtest results, strategy configurations, paper orders, and order statuses. Results must be retrievable and comparable. Keep generated or account-specific databases out of Git.

### 6.11 Terminal interface (`app.py`)
Start with a minimal runnable menu in Stage 1 (it can just show the 12 items and say "not implemented yet" for each), and make each later stage hook its feature into the menu as it is built, so I can run and try the program after every stage, not just at the end. The final menu: 1 Scan Markets, 2 View Trading Candidates, 3 Analyze Individual Stock, 4 View Technical Indicators, 5 Run Backtests, 6 Compare Strategies, 7 View Strategy Performance, 8 View Paper Trading Account, 9 Draft Paper Order, 10 View Trade History, 11 Settings, 12 Quit.

Use tables for candidates, showing entry, stop, target, quantitative score, and Claude's explanation. Keep the UI separate from core logic so Streamlit can be added without rewrites.

### 6.12 Visualization (`visualization.py`)
matplotlib charts for: prices, moving averages, VWAP, RSI, volume, detected patterns, entry and exit points, equity curves, drawdowns, and strategy comparisons. Save charts locally (git-ignored output folder). Keep it separate from trading calculations.

### 6.13 Future machine learning (not now)
Keep the architecture ready, but build the rule-based foundation first. If ML is added later, require chronological validation, out-of-sample testing, leakage prevention, appropriate metrics, and explainability where practical.

## 7. Testing and code quality

- Tools: pytest, Ruff, mypy, type hints, docstrings, structured logging, Pydantic validation.
- **Mock all IBKR and Claude API calls. Never make live API calls in automated tests.** Tests must not need IBKR or Anthropic credentials.
- Write tests for every important calculation and component. Cover: missing data, invalid responses, API failures, disconnections, wrong account IDs, risk-limit violations, invalid orders, invalid Claude JSON, and historical-data edge cases.
- Run tests after each stage and fix failures before moving on.
- **Never claim a test passed unless you ran it.** Never claim IBKR connectivity works unless it was tested with a configured paper account. Never claim the Claude integration works unless it was tested with valid API access. Clearly separate "implemented" from "verified."

## 8. GitHub Actions

`.github/workflows/tests.yml`: on push and pull request, install dependencies, run pytest, run Ruff, and run mypy where practical. No credentials needed. The project must install cleanly from a fresh clone.

## 9. README

Professional and portfolio-ready, with: overview, the problem, motivation, architecture, data-flow diagram, technologies, installation, environment configuration, IBKR API setup, Claude API setup, example usage, strategy descriptions, indicator formulas, backtesting methodology, performance metrics, risk-management methodology, screenshots section, limitations, security considerations, future improvements, and an educational disclaimer (not financial advice).

Include this diagram:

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

## 10. Git and GitHub

- Initialize Git on branch `main`. Create `.gitignore` before the first commit. It must cover: `.env`, `__pycache__/`, `.venv/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, generated databases, logs, temporary files, charts output, and sensitive account data.
- Make small, descriptive commits throughout.
- **Remote policy:** you have standing permission to create ONE private GitHub repository for this project, named `trading-assistant`, in Stage 1, using the already-authenticated `gh` CLI (`gh repo create trading-assistant --private --source=. --remote=origin`). If `origin` is already set and points to a private repo, just use it. If `gh` is not logged in, or the repo exists but is public or not set as `origin`, stop and ask me. Never create a public repository.
- After creating it, push to `origin main` (and the stage tags) only after a stage is complete, all tests pass, and a secret scan of tracked files and staged changes finds nothing. Never push if the scan finds anything. Never force-push. Never rewrite history. Never change repository visibility.
- Before the repo is made public: scan all tracked files and the full Git history for secrets, confirm no `.env` or API key is present, and confirm tests pass.
- At the end, give me the exact commands to publish the project.

## 11. Staged workflow

Work in stages. **Never start the next stage until I type `continue`.**

At the start of every session, read `PROGRESS.md` to find the current stage. If it does not exist, begin with Stage 1.

After each stage:
1. Summarize what was implemented.
2. List files created or modified.
3. Explain important architectural decisions.
4. Run the relevant tests and show the real output.
5. Run the secret scan, commit, create an annotated Git tag for the checkpoint (`stage-1`, `stage-2a`, `stage-2b`, `stage-3`, and so on), and push the commits and the tag (per the remote policy above). Show the output.
6. Update `PROGRESS.md`: add the stage to an ordered completion log with its tag name, what is verified, what is only implemented, and open issues. Include this update in the stage's commit.
7. Tell me how to try what was just built in Terminal (the exact commands and which menu options to use).
8. List any external configuration I must complete.
9. List known limitations.
10. **Stop and wait for me to type `continue`.**

If something fails, diagnose and fix it before declaring the stage complete.

### Checkpoints and restarting

Each completed stage is a checkpoint: one commit (or a few) plus an annotated tag. If I say **"restart from Stage X"** (or "redo Stage X"):

1. Run `git status`. If there are uncommitted changes, show them and ask me what to do with them.
2. Tell me the plan: which tag you will restore (the checkpoint completed immediately before Stage X, according to the completion log in `PROGRESS.md`), and which later stages will be discarded. Wait for my "yes".
3. Save the current state first by creating a backup branch named `backup/before-restart-stage-X-YYYYMMDD` (and push it).
4. Make the working tree match the earlier checkpoint, including deleting files that did not exist then, and record that as a NEW commit on `main` ("Restart from Stage X"). Never rewrite history, never force-push, never delete tags.
5. Update `PROGRESS.md` (mark the discarded stages as not done; keep the backup branch noted), then redo Stage X following the normal after-stage steps and stop.

If I say **"skip to Stage X"** or **"do Stage X now"** without saying restart, do it on top of the current state, and warn me if any prerequisite stage is not complete.

## 12. Stages

**Stage 1: Project scaffold.** Inspect the directory. Create the structure, `pyproject.toml`, `requirements.txt`, `.gitignore`, `.env.example`, `config.py`, `__main__.py` with a minimal runnable menu (`python -m trading_assistant`), and `tests/test_config.py` as a first smoke test. Initialize Git on `main` (if not already), make the first commit, run the tests. Then create the private GitHub repo and push `main` and the `stage-1` tag, per the remote policy.

**Stage 2A: Market data layer (do now).** The provider interface, CSV provider, synthetic provider, watchlist-based scanning, and tests. After this stage everything else can be built and tested without IBKR.

**Stage 2B: Interactive Brokers (DEFERRED).** Do NOT start this until I say "start Stage 2B". Then: connection, paper-account verification, historical data retrieval, market scanner, error handling, the IBKR implementation of the data provider and `Broker` interface, and the connection test script. This stage requires a running TWS or IB Gateway with a paper account; tell me exactly what to set up first. After Stage 2A, go straight to Stage 3.

**Stage 3: Quantitative indicators.** Implementations, formula documentation, and unit tests.

**Stage 4: Pattern detection and strategy scoring.** All six patterns, the scoring system, and unit tests.

**Stage 5: Claude integration.** SDK client, prompts, Pydantic validation, numeric cross-checks, and mocked API tests.

**Stage 6: Risk management.** Position sizing, risk/reward, exposure limits, and tests.

**Stage 7: Backtesting.** Simulation, performance metrics, costs and slippage, chronological validation, strategy comparison, and tests.

**Stage 8: Storage and interface.** SQLite, terminal menu, wiring all modules together, paper-order drafting and confirmation, and mocked integration tests.

**Stage 9: Visualization and documentation.** Charts, README, MIT LICENSE, GitHub Actions workflow, linting, and type checking.

**Stage 10: Final integration and GitHub preparation.** Run all tests, security audit, scan the repo and Git history for secrets, verify a clean-virtualenv install, verify the paper-account safety mechanisms, and prepare publication instructions. If Stage 2B has not been done yet, verify the safety mechanisms with mocks only and state clearly that they have not been tested against a real paper account.

The end result should be a real, working, well-documented quantitative trading research platform.
