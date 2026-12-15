# Progress

Current stage: **Stage 10 complete. All stages are done.** The repository is ready to be made public by its owner; it is still private. Next: Stage 10 (final integration and GitHub
preparation), started only after the user types `continue`.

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
| 11 | Stage 2C: Stooq daily snapshot importer (revised design) | `stage-2c` | 2026-12-14 | Done |
| 12 | Stage 2E: Project overview documentation | `stage-2e` | 2026-12-14 | Done |
| 13 | Stage 2D: Future IBKR integration roadmap (documentation only) | `stage-2d` | 2026-12-14 | Done |
| 14 | Stage 10: Final integration and GitHub preparation | `stage-10` | 2026-12-15 | Done |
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

### Stage 2C: Stooq daily snapshot importer (`stage-2c`)

**Design change (user instruction, replaces the Stage 2C text in CLAUDE.md):**
Stooq ends its data service on 2027-01-01, so there is no downloader, no API key
and no network access. `scripts/import_stooq.py` (logic in `stooq_import.py`)
imports only the symbols listed, from a local, already-unzipped bulk **daily**
snapshot (`~/stooq-data/daily`, read-only), into git-ignored `data/stooq/`.

**Snapshot findings (read-only inspection):** 13,507 files and 13,505 symbols
(9,518 stock files and 3,989 ETF files; NASDAQ, NYSE and NYSE MKT). Files are
`<symbol>.us.txt` in exchange folders with spaces and numbered subfolders, with
the Stooq header (`PER=D`, `TIME=000000`, `YYYYMMDD` dates, no time zone).
History runs from 1962 to 2026-12-11. Every last bar is between 2026-07-01 and
2026-12-11 (survivorship). There are 7 empty files and 2 ETFs in two folders.
Symbols use `_` for preferred shares (mapped to `.`) and `-` for share classes.
Prices appear split- and dividend-adjusted, inferred from AAPL's 2020 split and
the KO and COST dividend evidence; volumes are fractional. Stooq's terms page
could not be read (empty response); secondary sources describe the data as
non-commercial.

**Added:** `--symbols` / `--symbols-file`, `--min-bars` (default 2,500, with
skipped symbols listed with their bar counts), `--stocks-only`, `--overwrite`
(never silent), and `--source` / `--dest`. Values are copied as original text
(only the date is reformatted). Files with any problem are reported and not
imported. Duplicates keep the longer history. The import writes `watchlist.csv`
and `IMPORT_METADATA.json` (source, snapshot date, adjustment inference,
survivorship and no-append warnings, per-file bar counts, date ranges, source
path and SHA-256). The app prints "static adjusted snapshot to 2026-12-11;
survivorship bias; not expected performance" at startup, at the top of
backtest, comparison and experiment results, and on charts. `.gitignore` gains
`data/stooq/`, `*.us.txt` and `IMPORT_METADATA.json`, and the secret scan now
fails on any tracked market data.

**Also fixed:** order levels (entry, stop, target) are rounded to whole cents
before the risk check, and drafts must be in whole cents. Simulated fills are
whole cents, rounded against the trader (buys up, sells down; a limit buy never
exceeds the limit). Quantities were already whole shares.

**Verified (run in this environment):**
- `pytest`: 409 passed (39 new). The importer is tested on small fake snapshots
  with the real folder layout: exact text preservation, CSV-provider loading of
  fractional volumes and 7-decimal prices, metadata, `--min-bars`, `_`
  symbols, duplicates, stocks-only, not found, invalid names, empty files,
  every invalid-data case (header, PER, TIME, duplicate dates, non-positive,
  field count, inconsistent OHLC), overwrite rules, the snapshot hashed
  unchanged, CLI exit codes and messages, and the script wrapper. The app
  caveat appears at startup and in backtest output, and not without metadata.
  Git-ignore rules are checked with `git check-ignore`, and the secret scan
  blocks committed market data (temp repo). Cent rounding is tested for helpers,
  draft validation, drafting before the risk check, refusal when levels
  collapse, all fills on adjusted prices, and the limit cap.
- The CSV validator already accepted fractional volume and 3+ decimal prices
  (now locked in by a test).
- Real snapshot, by hand: AAPL, KO, SPY, FITB_K, IQEL, TGHL and ZZZZ imported to
  a scratch folder in 0.45 s. AAPL's first row is identical to the source;
  short, empty, duplicate and missing symbols were reported. The app showed the
  caveat and ran a scan and a backtest on it. Nothing in `~/stooq-data` was
  modified after 2026-12-14 00:27 (checked with `find -newermt`).
- Ruff, Ruff format and strict mypy (43 files) are clean.

**Implemented but not verified:** none for this stage. Your own ~20-symbol
import has not been run (by design).

### Stage 2E: Project overview documentation (`stage-2e`)

Documentation only (no code, dependency or configuration changes). Stage 2D
was added later, after this stage; see below. Added `docs/PROJECT_OVERVIEW.md` for readers new to the project:
what it is, the pipeline (Python calculations vs Claude explanations), the
three data sources (synthetic, user CSV, the static Stooq daily snapshot) and
what is sent to Claude, capabilities counted from the code with a status label
each (Tested / Implemented, not verified / Not supported), limitations, and
verification status. The README gains a "What is this project?" paragraph and
an overview row in its documentation table.

**Documentation corrected to match the code:** order levels and simulated
fills have been whole cents since Stage 2C, but the README and
`docs/paper_trading.md` did not say so; both now do.

**Verified:** the full test suite, Ruff, Ruff format, strict mypy and the
secret scans pass; only `docs/`, `README.md` and `PROGRESS.md` changed.

### Stage 2D: Future IBKR integration roadmap (`stage-2d`)

Documentation only, done after Stage 2E. Added `docs/FUTURE_IBKR_INTEGRATION.md`,
a roadmap labelled **NOT IMPLEMENTED. NOT TESTED.** It covers IBKR
prerequisites, live market data, how an IBKR data provider and broker would fit
the existing interfaces, the safety rules a real integration would need first,
a verification checklist and the known unknowns. `CLAUDE.md` gained one
documentation exception (sections 0, 5 and 9) allowing this file and one README
link; its safety rules (section 3) are unchanged.

- **No code.** No dependency, setting, environment variable or test was added.
  No code path to IBKR exists, and the guard tests still enforce this.
- **Sources are weak.** IBKR's site refused automated access (HTTP 403) to 11 of
  12 pages, so most IBKR claims come from search-result excerpts or the
  deprecated GitHub API guide. Thirteen items are listed as UNVERIFIED.
- **Untested.** The project owner has no IBKR account or paper account; nothing
  in the roadmap has been run.

**Verified:** the full test suite, Ruff, Ruff format, strict mypy and the
secret scans pass; `requirements.txt`, `pyproject.toml`, `.env.example` and
`config.py` are unchanged.

### Stage 10: Final integration and GitHub preparation (`stage-10`)

**Verified (run on 2026-12-15):**
- **Tests and checks.** 410 tests pass (one new); Ruff, Ruff format and strict
  mypy (43 files) are clean; CI passes on Python 3.11 and 3.12.
- **Clean install.** A fresh clone from GitHub, in a new virtual environment
  with Python 3.12, installs without errors or warnings; all tests, Ruff and
  mypy pass there, and the `trading-assistant` command starts. No broker or
  IBKR package is installed.
- **Security audit.**
  - The secret scan of tracked files, staged changes and the full Git history
    finds nothing.
  - No `.env`, database, log, chart output, Stooq file or `IMPORT_METADATA.json`
    has ever been committed on any branch or tag.
  - Only `data/.gitkeep` and the synthetic `data/sample/` files (about 340 KB)
    are tracked under `data/`.
  - `.env.example` has only placeholders in every commit.
- **Authors.** One author and committer identity in the whole history; all
  commits carry a `Co-Authored-By: Claude Opus 5.5` trailer. One branch
  (`main`); 14 annotated stage tags.
- **Safety.** The guard tests pass:
  - no broker or network code in any module except the Claude analyst;
  - Claude cannot reach the order code;
  - order entry is disabled by default;
  - anything but `YES` sends nothing;
  - a broker change after confirmation is caught;
  - risk limits are re-checked.

  Also checked by hand in the app:
  - with order entry disabled, an order is only saved as a draft and no
    `YES` prompt is offered;
  - lowercase `yes` places nothing;
  - `YES` places a simulated order;
  - with `MIN_RISK_REWARD=3` every candidate is rejected and menu 9 refuses
    to draft.
- **End-to-end demo.** All menu options run on synthetic data and on 20
  imported Stooq symbols, using a throwaway database with Claude disabled so
  no billed call was possible. On the Stooq data:
  - the snapshot caveat is printed at startup and in backtest and comparison
    results;
  - intraday patterns are skipped with a message, and intraday strategies are
    not offered on daily data.

  The simulated cash and equity were reconciled by hand.

**Fixed:** train/validation/test periods were cut from the first watchlist
symbol's dates only. This was harmless on synthetic data, where every symbol
has the same dates. On the Stooq data, 10 of 20 symbols start before the first
symbol (from 1962 versus 1984), so up to 22 years of their history counted in
full-history results but in no period. The parameter experiment had the same
problem.
- **Fix.** Periods now come from the union of all symbols' sessions
  (`research.combined_sessions`), with a regression test.
- **After the fix.** Period trade counts add up to the full-history count, and
  the trade-weighted period expectancy matches the overall figure.

**Docs:**
- The Claude integration is labelled **implemented, not verified** in the
  README and `docs/claude_integration.md`; no real API call has been made.
- A real Stooq-derived price example was removed from the README,
  `docs/data.md` and `docs/backtesting.md`.
- The README CSV example now shows a row from the synthetic sample.

**Implemented, not verified:** the Claude integration (live API).

## Open issues / notes

- Live Claude verification pending (see Stage 5).
- Simulated fills at placement use the latest available bar (optimistic); a
  next-bar-open option would be more conservative.
- Backtest per-share commissions are overstated on deeply adjusted early
  history (imported data); a bps-only cost option would fix this.
- The scanner's dollar-volume filter uses the mean of the 20 bars before the
  latest bar (not only the latest bar); the price-range filter uses the latest
  close only.
- `CLAUDE.md` 6.2 describes the watchlist as "a text file of symbols"; the code
  uses `watchlist.csv` (a `symbol` column) or `WATCHLIST` in `.env`.
- `CLAUDE.md` Stage 2C still describes a Stooq downloader with an API key; the
  user replaced it for this task with the local-snapshot importer.
- Time-of-day-adjusted intraday relative volume is not used by the scanner.
- Scan criteria use code defaults; they are not yet editable from the menu or `.env`.
- The test suite takes 25-100 s depending on machine load.
