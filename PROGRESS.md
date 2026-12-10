# Progress

Current stage: **Stage 4 complete.** Next: Stage 5 (Claude integration),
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

## Open issues / notes

- Scores are judgement-based heuristics; whether any pattern has an edge is
  untested until Stage 7 backtests (historical-performance component pending).
- Scored candidates are not yet persisted (SQLite storage in Stage 8).

- Scan criteria use code defaults; they are not yet editable from the menu or `.env`.
- Bid-ask spread filtering and time-of-day-adjusted intraday relative volume
  need live quotes (Stage 2B).
- Logs go to stderr alongside the menu. Consider sending them to a `logs/` file in Stage 8.
- README is a placeholder; the full version is due in Stage 9 (LICENSE and CI also in Stage 9).
