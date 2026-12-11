"""Test doubles. No real broker or network is ever used in tests."""

from __future__ import annotations

from dataclasses import dataclass, field

from trading_assistant.orders import (
    AccountSnapshot,
    Broker,
    BrokerOrderIds,
    OrderDraft,
    OrderStatus,
    OrderUpdate,
)
from trading_assistant.risk_management import Position


@dataclass
class FakeBroker(Broker):
    """A scriptable in-memory broker.

    ``account_ids`` is consumed one value per ``account_id()`` call (the last
    value repeats), so tests can switch accounts between checks.
    ``connected_sequence`` works the same way for ``is_connected()``.
    """

    account_ids: list[str] = field(default_factory=lambda: ["DU1234567"])
    connected_sequence: list[bool] = field(default_factory=lambda: [True])
    equity: float = 100_000.0
    positions: tuple[Position, ...] = ()
    daily_pnl: float = 0.0
    reject_with: str | None = None
    statuses: list[OrderUpdate] = field(
        default_factory=lambda: [OrderUpdate(status=OrderStatus.SUBMITTED, message="working")]
    )
    placed: list[OrderDraft] = field(default_factory=list)
    cancelled: list[BrokerOrderIds] = field(default_factory=list)
    name: str = "fake-broker"

    def _next(self, values: list, attr: str) -> object:  # type: ignore[type-arg]
        value = values[0]
        if len(values) > 1:
            setattr(self, attr, values[1:])
        return value

    def is_connected(self) -> bool:
        return bool(self._next(self.connected_sequence, "connected_sequence"))

    def account_id(self) -> str:
        return str(self._next(self.account_ids, "account_ids"))

    def account_snapshot(self) -> AccountSnapshot:
        return AccountSnapshot(
            account_id=self.account_ids[0],
            equity=self.equity,
            positions=self.positions,
            daily_pnl=self.daily_pnl,
        )

    def place_bracket(self, draft: OrderDraft) -> BrokerOrderIds:
        if self.reject_with is not None:
            raise RuntimeError(self.reject_with)
        self.placed.append(draft)
        n = len(self.placed)
        return BrokerOrderIds(parent_id=f"P{n}", stop_id=f"S{n}", target_id=f"T{n}")

    def order_status(self, ids: BrokerOrderIds) -> OrderUpdate:
        update = self.statuses[0]
        if len(self.statuses) > 1:
            self.statuses = self.statuses[1:]
        return update

    def cancel(self, ids: BrokerOrderIds) -> None:
        self.cancelled.append(ids)
