# Storage and paper orders

## Storage (`storage.py`)

SQLite via the standard library, at `DATABASE_PATH` (default
`data/trading_assistant.db`, git-ignored because it can contain
account-specific data). Foreign keys are enforced; every row has a UTC
`created_at`; nested data is JSON, and fields used for filtering and comparison
are real columns.

| Table | Contents | Written by |
|-------|----------|-----------|
| `scan_runs`, `scan_results` | Scan criteria, errors, per-symbol metrics and pass/fail | Menus 1, 2 |
| `candidates` | Scored setups: pattern, levels, total score, effective R/R, rank | Menus 2, 3 |
| `indicator_values` | Every indicator value of each candidate | Menus 2, 3 |
| `score_components` | Every score component (raw, score, weight, availability, explanation) | Menus 2, 3 |
| `claude_analyses` | Payload, validated response, status, issues, request IDs | Menus 2, 3 (when used) |
| `strategy_configs` | Distinct backtest configurations (deduplicated by content) | Menus 5, 6 |
| `backtest_runs`, `backtest_trades` | Metrics and every trade, labelled (e.g. `comparison:test`) | Menus 5, 6 |
| `experiments` | Full parameter-research reports | Menu 6 |
| `orders`, `order_events` | Paper orders and an append-only status history | Menu 9 |

Menu 7 compares stored backtests and shows their trades; menu 10 shows orders
and their event history. A database error is logged and the menu carries on
without saving, so storage problems never block analysis.

## Paper orders (`orders.py`)

Orders are built against an abstract `Broker` (connect status, account ID,
account snapshot, place bracket, order status, cancel). Interactive Brokers
implements it in Stage 2B. Tests use a scriptable `FakeBroker`.

### Drafting (menu 9)

1. Pick one of the latest stored candidates (from menu 2 or 3).
2. The trade is sized and checked by `risk_management.assess_trade` against
   the broker's live account (or a flat account with `ACCOUNT_EQUITY` when no
   broker is connected). Every calculation is displayed.
3. If approved, a **bracket** order is drafted (limit entry at the planned
   entry, protective stop, profit target) and its summary shown: symbol,
   direction, entry, stop-loss, target, quantity, estimated maximum loss,
   estimated potential profit, reward/risk.
4. The draft is saved with status `draft`.

### Submission rules (enforced in `OrderManager.submit`, not in the UI)

| # | Rule | Failure result |
|---|------|----------------|
| 1 | `IBKR_ENABLE_ORDERS=true` (default false: read-only) | Refused |
| 2 | Broker connected | Refused |
| 3 | Account ID starts with `DU` (IBKR paper) | Refused |
| 4 | Risk re-check against the live account still approves the drafted quantity | Refused |
| 5 | The user types exactly `YES` (case-sensitive; surrounding spaces ignored) | Nothing sent |
| 6 | Connection and `DU` account re-verified **immediately before** sending | Refused |
| 7 | Bracket placed; broker rejection recorded as `rejected` | Recorded |

There is no option that enables live trading or skips the `DU` check. Claude
cannot reach this code: the analyst module does not import `orders` (checked by
a test that parses its imports), and Claude receives no tools.

### Statuses and partial fills

`draft → submitted → partially_filled → filled`, or `cancelled` / `rejected`.
Every change is appended to `order_events` with the filled quantity. A
partially filled order can be refreshed or have its unfilled remainder
cancelled. The filled part stays protected by its bracket stop.

### Before Stage 2B

There is no broker, so menu 9 drafts and saves orders and states why they were
not submitted. Menu 8 reports "IBKR not connected" and counts local drafts. The
full submission path is verified only with the fake broker in automated tests.
