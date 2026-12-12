# Progress

Current stage: **Stage 2B complete.** Next: Stage 10 (final integration and GitHub
preparation), started only after the user types `continue`. Stage 2C (data
download script) is deferred until the user says "start Stage 2C".

**Change of objective (2026-12-12):** the project is now terminal-only, with no
brokerage connection of any kind. Paper trading is simulated inside the program.
Stages 1-9 were completed under the earlier plan, which included an optional
brokerage integration; Stage 2B removed every trace of it and added the
simulated broker. The entries below describe the stages as built, worded for
the current design; Git history and the earlier tags keep the original text.

## Completion log

| # | Stage | Tag | Date | Status |
|---|-------|-----|------|--------|
| 1 | Stage 1: Project scaffold | `stage-1` | 2026-12-10 | Done |
| 2 | Stage 2A: Market data layer | `stage-2a` | 2026-12-10 | Done |
| 3 | Stage 3: Quantitative indicators | `stage-3` | 2026-12-10 | Done |
| 4 | Stage 4: Pattern detection and strategy scoring | `stage-4` | 2026-12-10 | Done |
| 5 | Stage 5: Claude integration | `stage-5` | 2026-12-10 | Done (live API not yet verified) |
| 6 | Stage 6: Risk management | `stage-6` | 2026-12-10 | Done |
| 7 | Stage 7: Backtesting and research | `stage-7` | 2026-12-10 | Done |
| 8 | Stage 8: Storage and interface | `stage-8` | 2026-12-10 | Done (broker path verified with a fake broker only) |
| 9 | Stage 9: Visualization and documentation | `stage-9` | 2026-12-11 | Done |
| 10 | Stage 2B: Remove the brokerage integration; simulated paper broker | `stage-2b` | 2026-12-12 | Done |
| – | Stage 2C: Data download script | – | – | Deferred |
| – | Stage 10: Final integration and GitHub preparation | – | – | Not started |

### Stage 1: Project scaffold (`stage-1`)

**Verified (run in this environment):**
- `pip install -e ".[dev]"` into `.venv` (Python 3.12.16, Homebrew) installs cleanly, with no warnings.
- `pytest`: 25 passed (config loading, safety defaults, secret masking, menu smoke tests).
- `ruff check`, `ruff format --check` and `mypy` (strict) are clean.
- `python -m trading_assistant` and the `trading-assistant` console script start the
  12-item menu; Settings (11) shows a masked config.
- `scripts/scan_secrets.py` detects a planted fake key and a tracked `.env` (checked in a throwaway repo).

**Implemented but not verified:** none.

### Stage 2A: Market data layer (`stage-2a`)

**Verified (run in this environment):**
- `pytest`: 82 passed (57 new). Covers bar validation and cleaning (missing values,
  duplicates, unsorted rows, OHLC violations, timezone conversion), synthetic
  provider (reproducibility, session hours, daily data equal to aggregated
  intraday), CSV provider (aliases, offsets, malformed files, mixed timezones,
  watchlist, path-traversal symbols), the provider factory,
  and the scanner (known-value metrics, inclusive filters, ranking ties, missing
  data, and no look-ahead past `as_of`).
- Ruff, Ruff format and strict mypy are clean.
- Menu item 1 (Scan Markets) runs with `DATA_SOURCE=synthetic` and `csv`
  (`data/sample`); the CSV results equal the synthetic results for the same symbols.

**Implemented but not verified:** none.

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

### Stage 8: Storage and interface (`stage-8`)

**Verified (run in this environment):**
- `pytest`: 326 passed (64 new).
  - Storage: round trips for scans, candidates (with indicator values and all
    score components), Claude analyses, backtests (config deduplication, trades
    summing to net P&L), experiments, orders and their event log; UTC
    timestamps; idempotent schema; foreign-key cascades and integrity.
  - Orders with a fake broker: order entry disabled by default, no broker,
    disconnected or unsuitable broker refused; anything but `YES` sends
    nothing; a change between confirmation and sending is caught by the
    second check; risk re-check against the account (daily loss, reduced
    quantity); successful placement recorded; rejection recorded; partial
    fills, refresh and cancel remainder.
  - Architecture: the Claude analyst and every core module are checked by
    parsing imports (no `orders` in the analyst).
  - Mocked integration: menu 2 -> 9 -> `YES` -> 10 -> 8 with a fake broker;
    drafts without a broker; menu 5 -> 7; a database failure does not break
    the menu; logs go to the file and the terminal shows warnings only.
- Manual run of menus 2, 9, 10, 8, 5 and 7 against a scratch database.
- Ruff, Ruff format and strict mypy are clean.

**Implemented but not verified:** none (the order path was exercised with a
fake broker; Stage 2B replaced it with the simulated broker).

### Stage 9: Visualization and documentation (`stage-9`)

**Verified (run in this environment):**
- `pytest`: 339 passed (13 new). Charts are real PNGs (price/volume/RSI with
  patterns, levels and trades; daily and intraday; equity and drawdown; strategy
  comparison), drawdown values, empty-input errors, unique file names, no
  `pyplot` global state; menus 3-6 save charts, and a chart failure does not
  break a menu.
- Charts inspected visually; fixed level-line visibility, unexplained volume
  colors, overlapping trade counts, legend/data collisions and VWAP bridging
  sessions. Palette validated with the data-viz palette checker (all hard checks
  pass; the contrast warning is met with legends, direct labels and terminal tables).
- Performance: `swing_levels` vectorized (proved identical on all synthetic
  symbols, timeframes, strengths and with missing values; about 40x faster), and
  pattern detections are reused across strategies and periods (tested identical).
  The full suite went from 216 s to about 98 s on a loaded machine.
- README rewritten; MIT LICENSE; GitHub Actions workflow (Python 3.11 and 3.12:
  Ruff, Ruff format, mypy, pytest, secret scan with history). Local Ruff,
  format and strict mypy (src, tests, scripts) are clean; history secret scan passes.

- GitHub Actions run for `stage-9`: both jobs (Python 3.11 and 3.12) passed
  Ruff, format, mypy, pytest and the history secret scan, so Python 3.11
  compatibility is verified in CI. A follow-up commit after the tag moved the
  workflow to `actions/checkout@v7` and `actions/setup-python@v7`, because
  GitHub flagged the Node 20 versions as deprecated.

**Implemented but not verified:** none for this stage.

### Stage 2B: Remove the brokerage integration; simulated paper broker (`stage-2b`)

**Removed:** the broker SDK dependency (and its mypy override), every broker
environment variable and setting (host, port, client ID, paper-port checks,
order-entry flag), the broker data-source value (now an unknown
`DATA_SOURCE`, a clear config error), the "not connected" menu fallbacks, the
account-ID checks, the broker-specific secret-scan pattern, the spread score
component (no quote data exists), and every reference in code, tests, docs,
README and this file.

**Added:** `sim_broker.py` (`SimulatedBroker`: fills against historical bars,
volume-capped partial fills, stop-first exits only on bars after a fill,
commissions and slippage, cash/positions/realized and unrealized P&L/equity,
SQLite persistence, advance and reset); `OrderManager` refuses any broker that
is not simulated (before the prompt and immediately before placing);
`PAPER_ORDERS_ENABLED` (default `false`) plus an ENABLE/DISABLE switch in
Settings; schema version 2 with in-place migration; menus 8 (account, **A**
advance, **R** reset), 9 (limit or market entry) and 10 (history and fills);
"Simulation evaluated through bars up to ..." after every evaluation; menus 2
and 3 size against the simulated account; `docs/paper_trading.md`.

**Verified (run in this environment):**
- `pytest`: 370 passed (28 new simulated-broker tests, plus rewritten config,
  order and menu tests). Hand-built bars with exact expected values: market and
  limit fills at placement, limits that wait and later fill (at the limit or at a
  better open), cancellation when a bar opens at or below the stop, exits only
  after the fill bar, target without slippage, stop with slippage, stop-first,
  gaps through stop and target, partial fills by volume, cancel remainder,
  zero-volume bars, rejections (no data, price beyond stop or target,
  insufficient cash) recorded by the order manager, risk-limit refusals against
  the simulated account, persistence across instances, reset, equity
  snapshots, today's P&L and the "evaluated through" line.
- Safety: a non-simulated broker is refused before the prompt and when it
  changes just before placing; anything but `YES` places nothing; order entry
  off by default and switchable only in Settings; every source module is
  parsed to confirm no broker SDK or networking import (only the Claude module
  uses the network).
- Menus: 2 -> 9 (market and limit) -> `YES` -> 10 -> 8, advance, reset with
  `RESET`, Settings ENABLE/DISABLE, draft-only when disabled. A manual end-to-end
  run against a scratch database reconciled cash, equity and unrealized P&L by
  hand.
- Broker SDK package uninstalled and project reinstalled from `pyproject.toml`; Ruff, Ruff
  format and strict mypy (40 files) are clean.

**Implemented but not verified:** none for this stage.

## Open issues / notes

- Live Claude verification pending (see Stage 5).
- Simulated fills at placement use the latest available bar (optimistic); a
  next-bar-open option would be more conservative.
- `CLAUDE.md` 6.2 describes the watchlist as "a text file of symbols"; the code
  uses `watchlist.csv` (a `symbol` column) or `WATCHLIST` in `.env`. Not yet
  reconciled.
- Time-of-day-adjusted intraday relative volume is not used by the scanner.
- Scan criteria use code defaults; they are not yet editable from the menu or `.env`.
- The test suite takes 25-100 s depending on machine load; menu tests compute
  backtest history for scoring.
- Resolved: scanner metrics come from `indicators.py` (Stage 3); logs go to
  `LOG_FILE` and the terminal shows warnings only (Stage 8); risk checks now use
  the simulated account instead of a flat one (Stage 2B).
