"""SQLite persistence for scans, candidates, analyses, backtests and orders.

Every row carries a UTC ``created_at`` timestamp. Nested structures are stored
as JSON, and the fields that are filtered or compared get real columns. The
database file (``DATABASE_PATH``, default ``data/trading_assistant.db``) is
git-ignored because it may contain account-specific data.

Tables (schema version 2):

* ``scan_runs`` / ``scan_results``: watchlist scans and per-symbol metrics.
* ``candidates`` / ``indicator_values`` / ``score_components``: detected and
  scored setups, with every indicator value and score component for auditing.
* ``claude_analyses``: payload, validated response, status and issues.
* ``strategy_configs``, ``backtest_runs`` / ``backtest_trades``: configurations,
  metrics and trades, comparable across runs.
* ``experiments``: parameter-research reports.
* ``orders`` / ``order_events``: simulated orders and an append-only status log.
* ``sim_state``, ``sim_orders``, ``sim_fills``, ``sim_account_history``: the
  simulated paper broker's account, its brackets, every fill, and equity
  snapshots taken at each evaluation (see ``sim_broker.py``).

Version 1 databases are migrated in place (new tables plus the ``orders.timeframe``
column); nothing is deleted.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from trading_assistant.backtesting import BacktestResult
    from trading_assistant.candidates import CandidateReport
    from trading_assistant.claude_analyst import ClaudeAnalysis
    from trading_assistant.orders import BrokerOrderIds, OrderDraft, OrderStatus
    from trading_assistant.research import ExperimentReport
    from trading_assistant.scanner import ScanResult
    from trading_assistant.scoring import ScoredCandidate

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    criteria_json TEXT NOT NULL,
    errors_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scan_results (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    passed INTEGER NOT NULL,
    metrics_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    scan_id INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    pattern TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    trigger_price REAL NOT NULL,
    entry REAL NOT NULL,
    stop_loss REAL NOT NULL,
    target REAL NOT NULL,
    total_score REAL NOT NULL,
    effective_risk_reward REAL NOT NULL,
    rank INTEGER,
    pattern_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_candidates_created ON candidates(created_at);
CREATE TABLE IF NOT EXISTS indicator_values (
    candidate_id INTEGER NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (candidate_id, name)
);
CREATE TABLE IF NOT EXISTS score_components (
    candidate_id INTEGER NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    available INTEGER NOT NULL,
    raw_value REAL,
    score REAL,
    weight REAL NOT NULL,
    explanation TEXT NOT NULL,
    PRIMARY KEY (candidate_id, name)
);

CREATE TABLE IF NOT EXISTS claude_analyses (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    scan_id INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
    model TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    request_ids_json TEXT NOT NULL,
    issues_json TEXT NOT NULL,
    payload_json TEXT,
    response_json TEXT
);

CREATE TABLE IF NOT EXISTS strategy_configs (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    strategy TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    config_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backtest_runs (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    config_id INTEGER NOT NULL REFERENCES strategy_configs(id),
    label TEXT NOT NULL,
    strategy TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    symbols_json TEXT NOT NULL,
    period_start TEXT,
    period_end TEXT,
    total_trades INTEGER NOT NULL,
    expectancy_r REAL,
    sharpe REAL,
    max_drawdown_pct REAL NOT NULL,
    cumulative_return_pct REAL NOT NULL,
    metrics_json TEXT NOT NULL,
    skipped_json TEXT NOT NULL,
    errors_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_backtests_strategy ON backtest_runs(strategy, timeframe);
CREATE TABLE IF NOT EXISTS backtest_trades (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    entry_time TEXT NOT NULL,
    exit_time TEXT NOT NULL,
    net_pnl REAL NOT NULL,
    r_multiple REAL NOT NULL,
    trade_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    strategy TEXT NOT NULL,
    combinations INTEGER NOT NULL,
    selected_json TEXT,
    report_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    entry_type TEXT NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    target REAL NOT NULL,
    max_loss REAL NOT NULL,
    potential_profit REAL NOT NULL,
    risk_reward REAL NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    filled_quantity INTEGER NOT NULL DEFAULT 0,
    avg_fill_price REAL,
    account_id TEXT,
    broker_ids_json TEXT,
    timeframe TEXT NOT NULL DEFAULT '1d'
);
CREATE TABLE IF NOT EXISTS order_events (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    filled_quantity INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sim_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sim_orders (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    entry_type TEXT NOT NULL,
    limit_price REAL,
    stop_loss REAL NOT NULL,
    target REAL NOT NULL,
    quantity INTEGER NOT NULL,
    filled_quantity INTEGER NOT NULL DEFAULT 0,
    avg_entry_price REAL,
    status TEXT NOT NULL,
    placed_bar TEXT NOT NULL,
    last_evaluated_bar TEXT NOT NULL,
    last_fill_bar TEXT,
    exit_bar TEXT,
    exit_price REAL,
    exit_reason TEXT,
    realized_pnl REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sim_fills (
    id INTEGER PRIMARY KEY,
    sim_order_id INTEGER NOT NULL REFERENCES sim_orders(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    bar_time TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL NOT NULL,
    commission REAL NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sim_account_history (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    through TEXT NOT NULL,
    cash REAL NOT NULL,
    equity REAL NOT NULL,
    realized_pnl REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    open_positions INTEGER NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


def _ts(value: Any) -> str:
    return str(pd.Timestamp(value).isoformat())


class Storage:
    """Thin repository over one SQLite database."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self._conn.commit()

    def _migrate(self) -> None:
        """Bring older databases up to date without deleting anything."""
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(orders)")}
        if "timeframe" not in columns:
            self._conn.execute("ALTER TABLE orders ADD COLUMN timeframe TEXT NOT NULL DEFAULT '1d'")

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def schema_version(self) -> int:
        """Stored schema version."""
        row = self._conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row["value"])

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Run a read-only query and return plain dicts."""
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # --- Scans and candidates ---------------------------------------------------

    def save_scan(self, result: ScanResult) -> int:
        """Store a scan run and every symbol's metrics."""
        with self._tx() as db:
            cur = db.execute(
                "INSERT INTO scan_runs(created_at, provider, criteria_json, errors_json) "
                "VALUES (?, ?, ?, ?)",
                (
                    _now(),
                    result.provider,
                    _json(result.criteria.model_dump(mode="json")),
                    _json(result.errors),
                ),
            )
            scan_id = int(cur.lastrowid or 0)
            for metrics in (*result.candidates, *result.rejected):
                db.execute(
                    "INSERT INTO scan_results(scan_id, symbol, passed, metrics_json) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        scan_id,
                        metrics.symbol,
                        int(metrics.passed),
                        _json(metrics.model_dump(mode="json")),
                    ),
                )
        return scan_id

    def save_candidates(
        self, candidates: Sequence[ScoredCandidate], source: str, scan_id: int | None = None
    ) -> list[int]:
        """Store scored setups with their indicator values and score components."""
        ids = []
        with self._tx() as db:
            for c in candidates:
                p = c.pattern
                cur = db.execute(
                    "INSERT INTO candidates(created_at, scan_id, source, symbol, pattern, "
                    "timeframe, detected_at, trigger_price, entry, stop_loss, target, "
                    "total_score, effective_risk_reward, rank, pattern_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        _now(),
                        scan_id,
                        source,
                        p.symbol,
                        p.pattern.value,
                        p.timeframe.value,
                        _ts(p.detected_at),
                        p.trigger_price,
                        p.entry,
                        p.stop_loss,
                        p.target,
                        c.total_score,
                        c.effective_risk_reward,
                        c.rank,
                        _json(p.model_dump(mode="json")),
                    ),
                )
                cid = int(cur.lastrowid or 0)
                ids.append(cid)
                db.executemany(
                    "INSERT INTO indicator_values(candidate_id, name, value) VALUES (?, ?, ?)",
                    [(cid, k, v) for k, v in p.indicators.items()],
                )
                db.executemany(
                    "INSERT INTO score_components(candidate_id, name, available, raw_value, "
                    "score, weight, explanation) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            cid,
                            comp.name,
                            int(comp.available),
                            comp.raw_value,
                            comp.score,
                            comp.weight,
                            comp.explanation,
                        )
                        for comp in c.components
                    ],
                )
        return ids

    def save_candidate_report(self, report: CandidateReport) -> tuple[int, list[int]]:
        """Store the scan and the ranked candidates of a candidate report."""
        scan_id = self.save_scan(report.scan)
        return scan_id, self.save_candidates(report.candidates, "watchlist", scan_id)

    def latest_candidates(self, limit: int = 20) -> list[dict[str, Any]]:
        """Candidates from the most recent save (same created_at batch), best first."""
        row = self._conn.execute("SELECT MAX(created_at) AS t FROM candidates").fetchone()
        if row is None or row["t"] is None:
            return []
        return self.query(
            "SELECT * FROM candidates WHERE created_at = ? ORDER BY rank IS NULL, rank, "
            "total_score DESC LIMIT ?",
            (row["t"], limit),
        )

    def candidate_components(self, candidate_id: int) -> list[dict[str, Any]]:
        """Score components of one stored candidate."""
        return self.query(
            "SELECT * FROM score_components WHERE candidate_id = ? ORDER BY name", (candidate_id,)
        )

    # --- Claude -------------------------------------------------------------------

    def save_claude_analysis(self, analysis: ClaudeAnalysis, scan_id: int | None = None) -> int:
        """Store an analysis attempt (verified, rejected or unavailable)."""
        with self._tx() as db:
            cur = db.execute(
                "INSERT INTO claude_analyses(created_at, scan_id, model, status, attempts, "
                "request_ids_json, issues_json, payload_json, response_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    scan_id,
                    analysis.model,
                    analysis.status,
                    analysis.attempts,
                    _json(list(analysis.request_ids)),
                    _json(list(analysis.issues)),
                    _json(analysis.payload) if analysis.payload is not None else None,
                    _json(analysis.response.model_dump(mode="json"))
                    if analysis.response is not None
                    else None,
                ),
            )
            return int(cur.lastrowid or 0)

    # --- Backtests ----------------------------------------------------------------

    def _config_id(
        self, db: sqlite3.Connection, strategy: str, timeframe: str, config: dict[str, Any]
    ) -> int:
        fingerprint = _json(config)
        row = db.execute(
            "SELECT id FROM strategy_configs WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        if row is not None:
            return int(row["id"])
        cur = db.execute(
            "INSERT INTO strategy_configs(created_at, fingerprint, strategy, timeframe, "
            "config_json) VALUES (?, ?, ?, ?, ?)",
            (_now(), fingerprint, strategy, timeframe, fingerprint),
        )
        return int(cur.lastrowid or 0)

    def save_backtest(self, result: BacktestResult, label: str = "") -> int:
        """Store a backtest run, its configuration and every trade."""
        record = result.to_record()
        cfg = result.config
        m = result.metrics
        with self._tx() as db:
            config_id = self._config_id(
                db, record["strategy"], record["timeframe"], record["config"]
            )
            cur = db.execute(
                "INSERT INTO backtest_runs(created_at, config_id, label, strategy, timeframe, "
                "symbols_json, period_start, period_end, total_trades, expectancy_r, sharpe, "
                "max_drawdown_pct, cumulative_return_pct, metrics_json, skipped_json, "
                "errors_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    config_id,
                    label,
                    record["strategy"],
                    record["timeframe"],
                    _json(record["symbols"]),
                    cfg.start.isoformat() if cfg.start else None,
                    cfg.end.isoformat() if cfg.end else None,
                    m.total_trades,
                    m.expectancy_r,
                    m.sharpe,
                    m.max_drawdown_pct,
                    m.cumulative_return_pct,
                    _json(record["metrics"]),
                    _json(record["skipped"]),
                    _json(record["errors"]),
                ),
            )
            run_id = int(cur.lastrowid or 0)
            db.executemany(
                "INSERT INTO backtest_trades(run_id, symbol, entry_time, exit_time, net_pnl, "
                "r_multiple, trade_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        t.symbol,
                        _ts(t.entry_time),
                        _ts(t.exit_time),
                        t.net_pnl,
                        t.r_multiple,
                        _json(t.model_dump(mode="json")),
                    )
                    for t in result.trades
                ],
            )
        return run_id

    def list_backtests(
        self, strategy: str | None = None, timeframe: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Stored backtest runs, newest first."""
        sql = "SELECT * FROM backtest_runs WHERE 1=1"
        params: list[Any] = []
        if strategy:
            sql += " AND strategy = ?"
            params.append(strategy)
        if timeframe:
            sql += " AND timeframe = ?"
            params.append(timeframe)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return self.query(sql, params)

    def backtest_trades(self, run_id: int) -> list[dict[str, Any]]:
        """Trades of one stored run, in entry order."""
        return self.query(
            "SELECT * FROM backtest_trades WHERE run_id = ? ORDER BY entry_time", (run_id,)
        )

    def save_experiment(self, report: ExperimentReport) -> int:
        """Store a parameter experiment report."""
        with self._tx() as db:
            cur = db.execute(
                "INSERT INTO experiments(created_at, strategy, combinations, selected_json, "
                "report_json) VALUES (?, ?, ?, ?, ?)",
                (
                    _now(),
                    report.strategy.value,
                    report.combinations_tried,
                    _json(report.selected.params) if report.selected else None,
                    _json(report.model_dump(mode="json")),
                ),
            )
            return int(cur.lastrowid or 0)

    # --- Orders ---------------------------------------------------------------------

    def save_order(self, draft: OrderDraft, status: OrderStatus, message: str) -> int:
        """Store a new order and its first event."""
        now = _now()
        with self._tx() as db:
            cur = db.execute(
                "INSERT INTO orders(created_at, updated_at, symbol, direction, quantity, "
                "entry_type, entry_price, stop_loss, target, max_loss, potential_profit, "
                "risk_reward, source, status, timeframe) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    now,
                    draft.symbol,
                    draft.direction,
                    draft.quantity,
                    draft.entry_type.value,
                    draft.entry_price,
                    draft.stop_loss,
                    draft.target,
                    draft.max_loss,
                    draft.potential_profit,
                    draft.risk_reward,
                    draft.source,
                    status.value,
                    draft.timeframe.value,
                ),
            )
            order_id = int(cur.lastrowid or 0)
            db.execute(
                "INSERT INTO order_events(order_id, created_at, status, message) "
                "VALUES (?, ?, ?, ?)",
                (order_id, now, status.value, message),
            )
        return order_id

    def update_order_status(
        self,
        order_id: int,
        status: OrderStatus,
        message: str,
        filled_quantity: int | None = None,
        avg_fill_price: float | None = None,
    ) -> None:
        """Record a status change; the event log keeps every step."""
        now = _now()
        with self._tx() as db:
            row = db.execute(
                "SELECT filled_quantity FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"order {order_id} not found")
            filled = row["filled_quantity"] if filled_quantity is None else filled_quantity
            db.execute(
                "UPDATE orders SET status = ?, updated_at = ?, filled_quantity = ?, "
                "avg_fill_price = COALESCE(?, avg_fill_price) WHERE id = ?",
                (status.value, now, filled, avg_fill_price, order_id),
            )
            db.execute(
                "INSERT INTO order_events(order_id, created_at, status, filled_quantity, message) "
                "VALUES (?, ?, ?, ?, ?)",
                (order_id, now, status.value, filled, message),
            )

    def set_order_broker_ids(self, order_id: int, ids: BrokerOrderIds, account_id: str) -> None:
        """Remember broker order IDs and the account an order went to."""
        with self._tx() as db:
            db.execute(
                "UPDATE orders SET broker_ids_json = ?, account_id = ?, updated_at = ? "
                "WHERE id = ?",
                (_json(ids.model_dump()), account_id, _now(), order_id),
            )

    def get_order(self, order_id: int) -> dict[str, Any] | None:
        """One order, or ``None``."""
        rows = self.query("SELECT * FROM orders WHERE id = ?", (order_id,))
        return rows[0] if rows else None

    def list_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        """Orders, newest first."""
        return self.query("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,))

    def order_events(self, order_id: int) -> list[dict[str, Any]]:
        """Status history of one order, oldest first."""
        return self.query("SELECT * FROM order_events WHERE order_id = ? ORDER BY id", (order_id,))

    # --- Simulated broker -------------------------------------------------------------

    _SIM_ORDER_FIELDS = frozenset(
        {
            "updated_at",
            "filled_quantity",
            "avg_entry_price",
            "status",
            "last_evaluated_bar",
            "last_fill_bar",
            "exit_bar",
            "exit_price",
            "exit_reason",
            "realized_pnl",
            "message",
        }
    )

    _SIM_ORDER_INSERT_FIELDS = _SIM_ORDER_FIELDS | frozenset(
        {
            "symbol",
            "timeframe",
            "entry_type",
            "limit_price",
            "stop_loss",
            "target",
            "quantity",
            "placed_bar",
        }
    )

    def sim_get_state(self, key: str) -> str | None:
        """A simulated-account setting, or ``None``."""
        row = self._conn.execute("SELECT value FROM sim_state WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def sim_set_state(self, key: str, value: str) -> None:
        """Store a simulated-account setting."""
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO sim_state(key, value) VALUES (?, ?)", (key, value))

    def sim_insert_order(self, fields: dict[str, Any]) -> int:
        """Insert a simulated bracket order and return its ID."""
        unknown = set(fields) - self._SIM_ORDER_INSERT_FIELDS
        if unknown:
            raise ValueError(f"unknown sim_orders fields: {sorted(unknown)}")
        now = _now()
        row = {"created_at": now, "updated_at": now, **fields}
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self._tx() as db:
            cur = db.execute(
                f"INSERT INTO sim_orders({columns}) VALUES ({marks})",
                tuple(row.values()),
            )
            return int(cur.lastrowid or 0)

    def sim_update_order(self, sim_order_id: int, **fields: Any) -> None:
        """Update allowed fields of a simulated order."""
        unknown = set(fields) - self._SIM_ORDER_FIELDS
        if unknown:
            raise ValueError(f"unknown sim_orders fields: {sorted(unknown)}")
        fields = {"updated_at": _now(), **fields}
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self._tx() as db:
            db.execute(
                f"UPDATE sim_orders SET {assignments} WHERE id = ?",
                (*fields.values(), sim_order_id),
            )

    def sim_get_order(self, sim_order_id: int) -> dict[str, Any] | None:
        """One simulated order, or ``None``."""
        rows = self.query("SELECT * FROM sim_orders WHERE id = ?", (sim_order_id,))
        return rows[0] if rows else None

    def sim_orders(self, statuses: Sequence[str] | None = None) -> list[dict[str, Any]]:
        """Simulated orders, oldest first, optionally filtered by status."""
        if not statuses:
            return self.query("SELECT * FROM sim_orders ORDER BY id")
        marks = ", ".join("?" for _ in statuses)
        return self.query(
            f"SELECT * FROM sim_orders WHERE status IN ({marks}) ORDER BY id",
            tuple(statuses),
        )

    def sim_add_fill(
        self,
        sim_order_id: int,
        bar_time: str,
        side: str,
        quantity: int,
        price: float,
        commission: float,
        reason: str,
    ) -> None:
        """Record one simulated fill."""
        with self._tx() as db:
            db.execute(
                "INSERT INTO sim_fills(sim_order_id, created_at, bar_time, side, quantity, "
                "price, commission, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (sim_order_id, _now(), bar_time, side, quantity, price, commission, reason),
            )

    def sim_fills(self, sim_order_id: int | None = None) -> list[dict[str, Any]]:
        """Simulated fills, oldest first."""
        if sim_order_id is None:
            return self.query("SELECT * FROM sim_fills ORDER BY id")
        return self.query(
            "SELECT * FROM sim_fills WHERE sim_order_id = ? ORDER BY id", (sim_order_id,)
        )

    def sim_add_history(
        self,
        through: str,
        cash: float,
        equity: float,
        realized_pnl: float,
        unrealized_pnl: float,
        open_positions: int,
    ) -> None:
        """Store an equity snapshot taken at an evaluation."""
        with self._tx() as db:
            db.execute(
                "INSERT INTO sim_account_history(created_at, through, cash, equity, "
                "realized_pnl, unrealized_pnl, open_positions) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_now(), through, cash, equity, realized_pnl, unrealized_pnl, open_positions),
            )

    def sim_history(self, limit: int = 100) -> list[dict[str, Any]]:
        """Equity snapshots, newest first."""
        return self.query("SELECT * FROM sim_account_history ORDER BY id DESC LIMIT ?", (limit,))

    def sim_reset(self) -> None:
        """Delete the simulated account's orders, fills, history and settings."""
        with self._tx() as db:
            db.execute("DELETE FROM sim_fills")
            db.execute("DELETE FROM sim_orders")
            db.execute("DELETE FROM sim_account_history")
            db.execute("DELETE FROM sim_state WHERE key != 'orders_enabled'")
