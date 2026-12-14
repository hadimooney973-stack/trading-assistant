"""Order models, the ``Broker`` interface, and guarded simulated-order submission.

NO REAL TRADING. The only broker is the in-program simulated broker
(``sim_broker.py``). :class:`OrderManager` enforces every safety rule itself,
whatever the UI does:

1. Simulated order entry must be enabled (``PAPER_ORDERS_ENABLED``, off by
   default; it can be switched on in Settings).
2. The broker must declare itself simulated (``is_simulated()``). Any other
   broker is refused, so a real-broker code path cannot be added by accident.
3. The trade is re-checked against the risk limits using the simulated
   account's current state; it must still be approved at the drafted quantity.
4. The user must type exactly ``YES``.
5. Immediately before placing the order, the broker is verified again to be
   connected and simulated.
6. The order is a bracket: entry plus a protective stop and a profit target.

Claude never reaches this module: it has no tools, and nothing here takes its
output as input.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.config import RiskSettings
from trading_assistant.data_provider import BarSize
from trading_assistant.risk_management import (
    AccountState,
    Position,
    TradeProposal,
    TradeRiskAssessment,
    assess_trade,
)

if TYPE_CHECKING:
    from trading_assistant.storage import Storage

logger = logging.getLogger(__name__)

CONFIRMATION_WORD = "YES"
TICK = Decimal("0.01")


def round_to_cent(price: float) -> float:
    """Nearest cent, half up (order levels: entry, stop, target)."""
    return float(Decimal(repr(price)).quantize(TICK, rounding=ROUND_HALF_UP))


def cent_up(price: float) -> float:
    """Round up to the next cent (simulated buys pay at least this much)."""
    return float(Decimal(repr(price)).quantize(TICK, rounding=ROUND_CEILING))


def cent_down(price: float) -> float:
    """Round down to the cent (simulated sells receive at most this much)."""
    return float(Decimal(repr(price)).quantize(TICK, rounding=ROUND_FLOOR))


def is_whole_cents(price: float) -> bool:
    """True if ``price`` has no more than two decimals."""
    return Decimal(repr(price)) == Decimal(repr(price)).quantize(TICK)


class OrderStatus(StrEnum):
    """Lifecycle of a bracket order.

    ``filled`` means the entry is fully filled and the stop and target are
    working; ``closed`` means the position has exited at its stop or target.
    """

    DRAFT = "draft"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CLOSED = "closed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


TERMINAL_STATUSES = frozenset({OrderStatus.CLOSED, OrderStatus.CANCELLED, OrderStatus.REJECTED})


class EntryType(StrEnum):
    """Entry order type. Limit at the planned entry avoids chasing a moving price."""

    LIMIT = "limit"
    MARKET = "market"


class OrderDraft(BaseModel):
    """A long bracket order, with its risk figures, before submission."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    direction: str = "long"
    quantity: int = Field(gt=0)
    entry_type: EntryType = EntryType.LIMIT
    entry_price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    target: float = Field(gt=0)
    max_loss: float = Field(ge=0)
    potential_profit: float
    risk_reward: float
    timeframe: BarSize = BarSize.DAY_1
    source: str = ""

    @model_validator(mode="after")
    def _levels(self) -> OrderDraft:
        if self.direction != "long":
            raise ValueError("only long orders are supported")
        if not self.stop_loss < self.entry_price < self.target:
            raise ValueError("long order requires stop_loss < entry_price < target")
        for name in ("entry_price", "stop_loss", "target"):
            if not is_whole_cents(getattr(self, name)):
                raise ValueError(f"{name} must be in whole cents")
        return self

    @classmethod
    def from_assessment(
        cls,
        assessment: TradeRiskAssessment,
        source: str = "",
        timeframe: BarSize = BarSize.DAY_1,
        entry_type: EntryType = EntryType.LIMIT,
    ) -> OrderDraft:
        """Draft from an approved risk assessment (the only way to get a quantity)."""
        if not assessment.approved or assessment.quantity < 1:
            raise OrderSafetyError(
                "the risk check rejected this trade: " + "; ".join(assessment.rejection_reasons)
            )
        p = assessment.proposal
        return cls(
            symbol=p.symbol,
            quantity=assessment.quantity,
            entry_price=p.entry,
            stop_loss=p.stop_loss,
            target=p.target,
            max_loss=assessment.potential_loss,
            potential_profit=assessment.potential_profit,
            risk_reward=assessment.risk_reward,
            timeframe=timeframe,
            entry_type=entry_type,
            source=source,
        )

    def summary(self) -> dict[str, str]:
        """Everything shown before submission (CLAUDE.md 6.9)."""
        return {
            "Symbol": self.symbol,
            "Bars": self.timeframe.value,
            "Direction": self.direction.upper(),
            "Entry": f"{self.entry_type.value} {self.entry_price:,.2f}",
            "Stop-loss": f"{self.stop_loss:,.2f}",
            "Target": f"{self.target:,.2f}",
            "Quantity": f"{self.quantity:,}",
            "Estimated maximum loss": f"{self.max_loss:,.2f}",
            "Estimated potential profit": f"{self.potential_profit:,.2f}",
            "Reward/risk": f"{self.risk_reward:.2f}",
        }


class BrokerOrderIds(BaseModel):
    """Broker identifiers of the three legs of a bracket."""

    model_config = ConfigDict(frozen=True)

    parent_id: str
    stop_id: str
    target_id: str


class OrderUpdate(BaseModel):
    """Status of a bracket as reported by the (simulated) broker."""

    model_config = ConfigDict(frozen=True)

    status: OrderStatus
    filled_quantity: int = Field(default=0, ge=0)
    avg_fill_price: float | None = None
    message: str = ""


class AccountSnapshot(BaseModel):
    """Account state reported by the (simulated) broker."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    equity: float = Field(gt=0)
    positions: tuple[Position, ...] = ()
    daily_pnl: float = 0.0

    def to_account_state(self) -> AccountState:
        """Convert for the risk checks."""
        return AccountState(equity=self.equity, positions=self.positions, daily_pnl=self.daily_pnl)


class Broker(ABC):
    """What order placement needs from a broker.

    The only implementation in this project is the in-program
    :class:`trading_assistant.sim_broker.SimulatedBroker`. There is no code
    path to a real brokerage, and :class:`OrderManager` refuses any broker whose
    :meth:`is_simulated` is not ``True``.
    """

    name: str = "broker"

    @abstractmethod
    def is_connected(self) -> bool:
        """True while the broker can accept orders."""

    @abstractmethod
    def is_simulated(self) -> bool:
        """True only for an in-program simulation (never for a real brokerage)."""

    @abstractmethod
    def account_id(self) -> str:
        """Identifier of the (simulated) account."""

    @abstractmethod
    def account_snapshot(self) -> AccountSnapshot:
        """Equity, open positions and today's P&L."""

    @abstractmethod
    def place_bracket(self, draft: OrderDraft) -> BrokerOrderIds:
        """Place entry + stop + target. Raise on rejection."""

    @abstractmethod
    def order_status(self, ids: BrokerOrderIds) -> OrderUpdate:
        """Current status of the bracket."""

    @abstractmethod
    def cancel(self, ids: BrokerOrderIds) -> None:
        """Cancel whatever part of the entry is still working."""


class OrderSafetyError(Exception):
    """An order was refused by a safety rule. The message says which."""


class SubmissionResult(BaseModel):
    """What happened to a submission attempt."""

    model_config = ConfigDict(frozen=True)

    submitted: bool
    status: OrderStatus
    message: str
    broker_ids: BrokerOrderIds | None = None
    filled_quantity: int = 0


ConfirmFn = Callable[[str], str]


class OrderManager:
    """Drafts, places and tracks simulated orders under the safety rules."""

    def __init__(
        self,
        broker: Broker | None,
        orders_enabled: bool,
        risk: RiskSettings,
        storage: Storage | None = None,
    ) -> None:
        self.broker = broker
        self.orders_enabled = orders_enabled
        self.risk = risk
        self.storage = storage

    # --- Checks ---------------------------------------------------------------

    def submission_blockers(self) -> list[str]:
        """Reasons placement is impossible right now (empty = allowed to ask)."""
        problems = []
        if not self.orders_enabled:
            problems.append("simulated order entry is disabled (enable it in Settings, menu 11)")
        if self.broker is None:
            problems.append("no simulated broker is available")
            return problems
        if not self.broker.is_simulated():
            problems.append("only the in-program simulated broker is allowed; order refused")
            return problems
        if not self.broker.is_connected():
            problems.append("the simulated broker is not available")
        return problems

    def account_state(self) -> AccountState:
        """The simulated account's state, or a flat account if there is none."""
        broker = self.broker
        if broker is not None and broker.is_simulated() and broker.is_connected():
            return broker.account_snapshot().to_account_state()
        return AccountState.flat(self.risk)

    # --- Drafting -------------------------------------------------------------

    def draft(
        self,
        proposal: TradeProposal,
        source: str = "",
        timeframe: BarSize = BarSize.DAY_1,
        entry_type: EntryType = EntryType.LIMIT,
    ) -> tuple[TradeRiskAssessment, OrderDraft | None]:
        """Assess a proposal and, if approved, build a draft (not saved, not placed).

        Entry, stop and target are rounded to whole cents **before** the risk
        check, so the displayed risk figures describe the order actually placed.

        Raises:
            OrderSafetyError: If rounding to cents leaves invalid levels.
        """
        entry = round_to_cent(proposal.entry)
        stop = round_to_cent(proposal.stop_loss)
        target = round_to_cent(proposal.target)
        if not stop < entry < target:
            raise OrderSafetyError(
                f"levels are too close together to trade in whole cents "
                f"(stop {stop:.2f}, entry {entry:.2f}, target {target:.2f})"
            )
        proposal = proposal.model_copy(update={"entry": entry, "stop_loss": stop, "target": target})
        assessment = assess_trade(proposal, self.account_state(), self.risk)
        if not assessment.approved:
            return assessment, None
        return assessment, OrderDraft.from_assessment(assessment, source, timeframe, entry_type)

    def save_draft(self, draft: OrderDraft) -> int | None:
        """Persist a draft with status DRAFT."""
        if self.storage is None:
            return None
        return self.storage.save_order(draft, OrderStatus.DRAFT, "draft created")

    # --- Placement ------------------------------------------------------------

    def submit(
        self, draft: OrderDraft, confirm: ConfirmFn, order_id: int | None = None
    ) -> SubmissionResult:
        """Place ``draft`` with the simulated broker after every check and a typed ``YES``."""
        blockers = self.submission_blockers()
        broker = self.broker
        if blockers or broker is None:
            return self._refused(order_id, "; ".join(blockers) or "no simulated broker")

        recheck = assess_trade(
            TradeProposal(
                symbol=draft.symbol,
                entry=draft.entry_price,
                stop_loss=draft.stop_loss,
                target=draft.target,
            ),
            self.account_state(),
            self.risk,
        )
        if not recheck.approved:
            return self._refused(
                order_id, "risk re-check failed: " + "; ".join(recheck.rejection_reasons)
            )
        if draft.quantity > recheck.quantity:
            return self._refused(
                order_id,
                f"quantity {draft.quantity} exceeds the {recheck.quantity} shares the risk "
                "limits now allow",
            )

        account = broker.account_id()
        answer = confirm(
            f"Place this SIMULATED order in account {account}? "
            f"Type {CONFIRMATION_WORD} to place it: "
        )
        if answer.strip() != CONFIRMATION_WORD:
            self._event(order_id, OrderStatus.DRAFT, "not confirmed; nothing was placed")
            return SubmissionResult(
                submitted=False,
                status=OrderStatus.DRAFT,
                message="not confirmed; nothing was placed",
            )

        # Re-verify immediately before placing: still available, still simulated.
        if not broker.is_connected() or not broker.is_simulated():
            return self._refused(
                order_id, "simulated-broker verification failed immediately before placing"
            )
        try:
            ids = broker.place_bracket(draft)
        except Exception as exc:  # the broker's own rejections; record and stop
            message = f"order rejected: {exc}"
            self._event(order_id, OrderStatus.REJECTED, message)
            logger.warning("order_rejected symbol=%s", draft.symbol)
            return SubmissionResult(submitted=False, status=OrderStatus.REJECTED, message=message)
        if self.storage is not None and order_id is not None:
            self.storage.set_order_broker_ids(order_id, ids, account)
        update = broker.order_status(ids)
        self._apply(order_id, update)
        logger.info("order_placed symbol=%s status=%s", draft.symbol, update.status.value)
        return SubmissionResult(
            submitted=update.status is not OrderStatus.REJECTED,
            status=update.status,
            message=update.message or "placed",
            broker_ids=ids,
            filled_quantity=update.filled_quantity,
        )

    def refresh(self, order_id: int, ids: BrokerOrderIds) -> OrderUpdate:
        """Fetch and record the latest status (partial fills, exits)."""
        if self.broker is None:
            raise OrderSafetyError("no simulated broker is available")
        update = self.broker.order_status(ids)
        self._apply(order_id, update)
        return update

    def sync_open_orders(self) -> int:
        """Refresh every stored order that is placed but not finished. Returns the count."""
        if self.storage is None or self.broker is None:
            return 0
        count = 0
        for row in self.storage.list_orders(limit=10_000):
            if not row.get("broker_ids_json") or row["status"] in TERMINAL_STATUSES:
                continue
            ids = BrokerOrderIds.model_validate_json(row["broker_ids_json"])
            self.refresh(int(row["id"]), ids)
            count += 1
        return count

    def cancel_remaining(self, order_id: int, ids: BrokerOrderIds) -> OrderUpdate:
        """Cancel the unfilled part of an entry; a filled part stays protected by its stop."""
        if self.broker is None:
            raise OrderSafetyError("no simulated broker is available")
        self.broker.cancel(ids)
        update = self.broker.order_status(ids)
        self._apply(order_id, update)
        return update

    # --- Recording ------------------------------------------------------------

    def _refused(self, order_id: int | None, message: str) -> SubmissionResult:
        self._event(order_id, OrderStatus.DRAFT, f"refused: {message}")
        logger.warning("order_refused reason=%s", message)
        return SubmissionResult(submitted=False, status=OrderStatus.DRAFT, message=message)

    def _event(self, order_id: int | None, status: OrderStatus, message: str) -> None:
        if self.storage is not None and order_id is not None:
            self.storage.update_order_status(order_id, status, message)

    def _apply(self, order_id: int | None, update: OrderUpdate) -> None:
        """Record an update, skipping it when nothing changed (no duplicate events)."""
        if self.storage is None or order_id is None:
            return
        current = self.storage.get_order(order_id)
        if (
            current is not None
            and current["status"] == update.status.value
            and current["filled_quantity"] == update.filled_quantity
        ):
            return
        self.storage.update_order_status(
            order_id,
            update.status,
            update.message,
            filled_quantity=update.filled_quantity,
            avg_fill_price=update.avg_fill_price,
        )


def utc_now() -> datetime:
    """Timezone-aware current time (UTC) for records."""
    return datetime.now(UTC)
