# Progress

Current stage: **Stage 7 complete.** Next: Stage 8 (storage and interface),
started only after the user types `continue`. Stage 2B (IBKR) is deferred until
the user says "start Stage 2B".

## Completion log

| # | Stage | Tag | Date | Status |
|---|-------|-----|------|--------|
| 1 | Stage 1: Project scaffold | `stage-1` | 2026-12-10 | Done |
| 2 | Stage 2A: Market data layer | `stage-2a` | 2026-12-10 | Done |
| – | Stage 2B: Interactive Brokers | – | – | Deferred |
| 3 | Stage 3: Quantitative indicators | `stage-3` | 2026-12-10 | Done |
| 4 | Stage 4: Pattern detection and strategy scoring | `stage-4` | 2026-12-10 | Done |
| 5 | Stage 5: Claude integration | `stage-5` | 2026-12-10 | Done (live API not yet verified) |
| 6 | Stage 6: Risk management | `stage-6` | 2026-12-10 | Done |
| 7 | Stage 7: Backtesting and research | `stage-7` | 2026-12-10 | Done |

### Stage 1: Project scaffold (`stage-1`)

**Verified (run in this environment):**
- `pip install -e ".[dev]"` into `.venv` (Python 3.12.16, Homebrew) installs cleanly, with no warnings.
- `pytest`: 25 passed (config loading, paper-port safety, secret masking, menu smoke tests).
- `ruff check`, `ruff format --check` and `mypy` (strict) are clean.
- `python -m trading_assistant` and the `trading-assistant` console script start the
  12-item menu; Settings (11) shows a masked config; 8 and 9 report "IBKR not connected".
- Live ports 7496 and 4001 are refused at startup, even with the custom-port opt-in.
- `scripts/scan_secrets.py` detects a planted fake key and a tracked `.env` (checked in a throwaway repo).

**Implemented but not verified:** none.

### Stage 2A: Market data layer (`stage-2a`)

**Verified (run in this environment):**
- `pytest`: 82 passed (57 new). Covers bar validation and cleaning (missing values,
  duplicates, unsorted rows, OHLC violations, timezone conversion), synthetic
  provider (reproducibility, session hours, daily data equal to aggregated
  intraday), CSV provider (aliases, offsets, malformed files, mixed timezones,
  watchlist, path-traversal symbols), factory (`ibkr` gives "not available yet"),
  and the scanner (known-value metrics, inclusive filters, ranking ties, missing
  data, and no look-ahead past `as_of`).
- Ruff, Ruff format and strict mypy are clean.
- Menu item 1 (Scan Markets) runs with `DATA_SOURCE=synthetic` and `csv`
  (`data/sample`); the CSV results equal the synthetic results for the same symbols.

**Implemented but not verified:** none. No IBKR code exists yet.

### Stage 3: Quantitative indicators (`stage-3`)

**Verified (run in this environment):**
- `pytest`: 116 passed (34 new). Covers hand-computed values for every indicator;
  EMA, RSI and ATR match independent loop-based reference implementations on
  synthetic data; warm-up, missing-value, zero-division and invalid-window edge
  cases; and look-ahead safety (truncation invariance on daily and 5-minute bars,
  plus a future-shock test).
- The scanner now uses `indicators.py`; its existing tests pass unchanged.
- Menu item 4 (View Technical Indicators) shows daily and 5-minute snapshots
  (synthetic and CSV); missing intraday data or short history is reported, not raised.
- Ruff, Ruff format and strict mypy are clean.

**Implemented but not verified:** none.

### Stage 4: Pattern detection and strategy scoring (`stage-4`)

**Verified (run in this environment):**
- `pytest`: 165 passed (49 new). Each of the six patterns has hand-built
  positive and negative cases (volume requirement, freshness, deep retrace, heavy
  flag volume, ORB cutoff and incomplete sessions, VWAP earliest time, bearish or
  weak spike bars, stop too wide). The shared stop/target rules are checked on
  every detection on synthetic daily and 5-minute data. Detections never use
  future bars (truncation tests on daily and 5-minute data).
- Scoring: curve interpolation and clamping, raw component values,
  renormalization over available components, effective R/R capped at overhead
  resistance, minimum backtest trades, monotonicity in relative volume,
  deterministic ranking and tie-breaks, and the candidate pipeline end to end.
- Menu 2 (ranked candidates) and 3 (single-stock breakdown) run on synthetic
  and CSV data. Ruff, Ruff format and strict mypy are clean.

**Implemented but not verified:** none.

### Stage 5: Claude integration (`stage-5`)

**Verified (run in this environment, all API calls mocked):**
- `pytest`: 197 passed (32 new). Covers the payload (compact, rounded, no raw
  history, no NaN); number extraction; the cross-check (invented numbers, wrong
  or unknown citations, wrong symbols, missing or duplicate candidates, rounded
  quotes, numbers quoted from evidence); one retry on invalid JSON, schema
  violations, extra fields (e.g. a `new_stop_loss`), hallucinated numbers and
  truncation; no retry on refusal; all SDK error classes mapped to safe messages
  that never contain the API key; no call without a model or candidates;
  request shape (no tools, JSON-schema output); menu flows (verified,
  declined = no call, rejected = Python-only, not configured).
- Ruff, Ruff format and strict mypy (now including `scripts/`) are clean.

**Implemented but NOT verified:**
- A real call to the Anthropic API. No credentials exist on this machine
  (no `.env`, no `ANTHROPIC_API_KEY`, `ant` CLI not installed). In particular, it
  is unverified that the API accepts the generated JSON schema and that real
  responses pass the cross-check. Run `python scripts/check_claude_analysis.py`
  once credentials are configured.

### Stage 6: Risk management (`stage-6`)

**Verified (run in this environment):**
- `pytest`: 224 passed (27 new). Hand-calculated sizing for each binding cap
  (risk budget, per-stock exposure, total exposure, daily-loss room), tie
  handling, flooring, costs in risk per share, open risk and the conservative
  daily-loss room, and every hard rejection (daily limit, max positions,
  already held, min reward/risk incl. the boundary, zero size, invalid levels).
  500 randomized trades never exceed any limit. Sizing has no confidence input
  (signature pinned). Portfolio exposure summary. New `.env` limits validated.
- Fixed: symbols typed in menu 3 are normalized (`golf` -> `GOLF`) before
  detection and risk checks; the scanner normalizes and reports invalid symbols.
- Menus 2 (`Qty`) and 3 (full risk block) show every calculation; strict limits
  show rejections. Ruff, Ruff format and strict mypy are clean.

**Implemented but not verified:** none.

### Stage 7: Backtesting and research (`stage-7`)

**Verified (run in this environment):**
- `pytest`: 262 passed (38 new). Execution rules on hand-built bars with exact
  expected fills: next-open entry with slippage, target (no slippage), stop
  (with slippage), stop-first on ambiguous bars, gaps through stop/target, entry
  gaps skipped, time exits, period-end exits, signals while in a position or on
  the last bar, intraday session exits and cross-session skips. Sizing matches
  the risk module; risk rejections are counted; no leverage; costs. Equity is
  marked to market and ends at realized P&L. Metrics against hand-computed
  values (win rate, expectancy and its SE, profit factor, drawdown, Sharpe and
  Sortino formulas, undefined cases). Completed trades are unchanged by later
  data. Research: ordered, non-overlapping split; parameter overrides and
  invalid combinations; test period evaluated exactly once for the selected
  combination; period runs never hold past the period end; warnings for
  multiple testing, small test samples, selection bias and a non-positive best
  validation result.
- Backtest history now feeds the historical_performance scoring component.
- Menus 5 and 6 run on synthetic data. Ruff, Ruff format and strict mypy are clean.

**Implemented but not verified:** none.

## Open issues / notes

- The test suite now takes about 25 s, mostly because menu tests compute
  backtest history for scoring. Acceptable; caching could be added in Stage 8.
- Backtest results are not yet persisted (Stage 8 storage).

- Risk checks assume a flat account until IBKR (Stage 2B) or paper-order
  tracking (Stage 8) supplies real positions and P&L.

- Live Claude verification pending (see Stage 5).
- Claude analyses are not yet persisted (SQLite storage in Stage 8).

- Scores are judgement-based heuristics; whether any pattern has an edge is
  untested until Stage 7 backtests (historical-performance component pending).
- Scored candidates are not yet persisted (SQLite storage in Stage 8).

- Scan criteria use code defaults; they are not yet editable from the menu or `.env`.
- Bid-ask spread filtering and time-of-day-adjusted intraday relative volume
  need live quotes (Stage 2B).
- Logs go to stderr alongside the menu. Consider sending them to a `logs/` file in Stage 8.
- README is a placeholder; the full version is due in Stage 9 (LICENSE and CI also in Stage 9).
