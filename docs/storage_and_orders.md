# Storage and orders

## Storage (`storage.py`)

SQLite via the standard library, at `DATABASE_PATH` (default
`data/trading_assistant.db`, git-ignored). Foreign keys are enforced, every row
has a UTC `created_at`, and nested data is stored as JSON. Fields used for
filtering and comparison are real columns. The schema is versioned (currently
2). Older databases are migrated in place, and nothing is deleted.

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
| `orders`, `order_events` | Simulated orders (with timeframe) and an append-only status history | Menu 9 (statuses updated by 8 and 10) |
| `sim_state` | Simulated account settings: starting cash, order-entry switch | Simulated broker, Settings |
| `sim_orders`, `sim_fills` | The simulated broker's brackets and every simulated fill | Simulated broker |
| `sim_account_history` | Cash, equity, realized and unrealized P&L at every evaluation | Simulated broker |

Menu 7 compares stored backtests and shows their trades, and menu 10 shows
simulated orders, their status history and fills. A database error is logged
and the menu carries on without saving, so storage problems never block
analysis.

## Orders (`orders.py`)

`orders.py` defines the order models (`OrderDraft`, `OrderUpdate`,
`AccountSnapshot`), the statuses, the `Broker` interface and `OrderManager`,
which enforces the safety rules. The only `Broker` implementation is the
in-program simulated broker. Its fill rules, accounting and the safety-rule
table are in [paper_trading.md](paper_trading.md).

Tests also use `tests/fakes.py::FakeBroker`, a scriptable in-memory broker
that injects failures: it disconnects, rejects orders, reports a non-simulated
broker, or scripts partial fills. These failure paths are therefore verified
independently of the simulation itself.
