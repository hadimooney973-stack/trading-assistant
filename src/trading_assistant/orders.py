"""Paper-order drafting and guarded submission through a ``Broker`` interface.

PAPER TRADING ONLY. :class:`OrderManager` enforces every safety rule itself,
whatever the UI does:

1. Order entry must be enabled (``IBKR_ENABLE_ORDERS=true``; off by default).
2. A broker must be connected and its account ID must start with ``DU``
   (an IBKR paper account). Anything else is refused.
3. The trade is re-checked against the risk limits using the broker's current
   account state; it must still be approved at the drafted quantity.
4. The user must type exactly ``YES``.
5. Immediately before placing the order, the connection and the ``DU`` account
   are verified again.
6. The order is a bracket: entry plus a protective stop and a profit target.

Claude never reaches this module: it has no tools, and nothing here takes its
output as input. Live trading is unsupported and no option enables it.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.config import IBKRSettings, RiskSettings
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
PAPER_ACCOUNT_PREFIX = "DU"


class OrderStatus(StrEnum):
    """Lifecycle of the entry order of a bracket."""

    DRAFT = "draft"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


TERMINAL_STATUSES = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})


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
    source: str = ""

    @model_validator(mode="after")
    def _levels(self) -> OrderDraft:
        if self.direction != "long":
            raise ValueError("only long orders are supported")
        if not self.stop_loss < self.entry_price < self.target:
            raise ValueError("long order requires stop_loss < entry_price < target")
        return self

    @classmethod
    def from_assessment(cls, assessment: TradeRiskAssessment, source: str = "") -> OrderDraft:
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
            source=source,
        )

    def summary(self) -> dict[str, str]:
        """Everything shown before submission (CLAUDE.md 6.9)."""
        return {
            "Symbol": self.symbol,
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
    """Status of the entry order as reported by the broker."""

    model_config = ConfigDict(frozen=True)

    status: OrderStatus
    filled_quantity: int = Field(default=0, ge=0)
    avg_fill_price: float | None = None
    message: str = ""


class AccountSnapshot(BaseModel):
    """Account state reported by the broker."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    equity: float = Field(gt=0)
    positions: tuple[Position, ...] = ()
    daily_pnl: float = 0.0

    def to_account_state(self) -> AccountState:
        """Convert for the risk checks."""
        return AccountState(equity=self.equity, positions=self.positions, daily_pnl=self.daily_pnl)


class Broker(ABC):
    """What order submission needs from a broker. IBKR implements it in Stage 2B."""

    name: str = "broker"

    @abstractmethod
    def is_connected(self) -> bool:
        """True while a session to the broker is open."""

    @abstractmethod
    def account_id(self) -> str:
        """The connected account's ID (paper accounts start with ``DU``)."""

    @abstractmethod
    def account_snapshot(self) -> AccountSnapshot:
        """Equity, open positions and today's P&L."""

    @abstractmethod
    def place_bracket(self, draft: OrderDraft) -> BrokerOrderIds:
        """Place entry + stop + target. Raise on rejection by the broker."""

    @abstractmethod
    def order_status(self, ids: BrokerOrderIds) -> OrderUpdate:
        """Current status of the entry order."""

    @abstractmethod
    def cancel(self, ids: BrokerOrderIds) -> None:
        """Cancel whatever part of the bracket is still working."""


class OrderSafetyError(Exception):
    """An order was refused by a safety rule. The message says which."""


def is_paper_account(account_id: str) -> bool:
    """True only for IBKR paper account IDs (``DU...``)."""
    cleaned = account_id.strip().upper()
    return len(cleaned) > len(PAPER_ACCOUNT_PREFIX) and cleaned.startswith(PAPER_ACCOUNT_PREFIX)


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
    """Drafts, submits and tracks paper orders under the safety rules."""

    def __init__(
        self,
        broker: Broker | None,
        ibkr: IBKRSettings,
        risk: RiskSettings,
        storage: Storage | None = None,
    ) -> None:
        self.broker = broker
        self.ibkr = ibkr
        self.risk = risk
        self.storage = storage

    # --- Checks ---------------------------------------------------------------

    def submission_blockers(self) -> list[str]:
        """Reasons submission is impossible right now (empty = allowed to ask)."""
        problems = []
        if not self.ibkr.enable_orders:
            problems.append("order entry is disabled (set IBKR_ENABLE_ORDERS=true to allow)")
        if self.broker is None:
            problems.append("IBKR not connected (broker support arrives in Stage 2B)")
            return problems
        if not self.broker.is_connected():
            problems.append("the broker is not connected")
            return problems
        if not is_paper_account(self.broker.account_id()):
            problems.append(
                "connected account is not a paper account (ID must start with DU); "
                "order execution is refused"
            )
        return problems

    def account_state(self) -> AccountState:
        """Live account state if a paper broker is connected, else a flat account."""
        if self.broker is not None and self.broker.is_connected():
            snapshot = self.broker.account_snapshot()
            if is_paper_account(snapshot.account_id):
                return snapshot.to_account_state()
        return AccountState.flat(self.risk)

    # --- Drafting -------------------------------------------------------------

    def draft(
        self, proposal: TradeProposal, source: str = ""
    ) -> tuple[TradeRiskAssessment, OrderDraft | None]:
        """Assess a proposal and, if approved, build a draft (not saved, not sent)."""
        assessment = assess_trade(proposal, self.account_state(), self.risk)
        if not assessment.approved:
            return assessment, None
        return assessment, OrderDraft.from_assessment(assessment, source)

    def save_draft(self, draft: OrderDraft) -> int | None:
        """Persist a draft with status DRAFT."""
        if self.storage is None:
            return None
        return self.storage.save_order(draft, OrderStatus.DRAFT, "draft created")

    # --- Submission -----------------------------------------------------------

    def submit(
        self, draft: OrderDraft, confirm: ConfirmFn, order_id: int | None = None
    ) -> SubmissionResult:
        """Submit ``draft`` after every safety check and an explicit ``YES``."""
        blockers = self.submission_blockers()
        broker = self.broker
        if blockers or broker is None:
            return self._refused(order_id, "; ".join(blockers) or "IBKR not connected")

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
            f"Submit this PAPER order to account {account}? Type {CONFIRMATION_WORD} to submit: "
        )
        if answer.strip() != CONFIRMATION_WORD:
            self._event(order_id, OrderStatus.DRAFT, "not confirmed; nothing was sent")
            return SubmissionResult(
                submitted=False, status=OrderStatus.DRAFT, message="not confirmed; nothing was sent"
            )

        # Re-verify paper status immediately before sending.
        if not broker.is_connected() or not is_paper_account(broker.account_id()):
            return self._refused(
                order_id, "paper-account verification failed immediately before submission"
            )
        try:
            ids = broker.place_bracket(draft)
        except Exception as exc:  # broker-specific errors; record and stop
            message = f"broker rejected the order: {type(exc).__name__}: {exc}"
            self._event(order_id, OrderStatus.REJECTED, message)
            logger.warning("order_rejected symbol=%s", draft.symbol)
            return SubmissionResult(submitted=False, status=OrderStatus.REJECTED, message=message)
        if self.storage is not None and order_id is not None:
            self.storage.set_order_broker_ids(order_id, ids, account)
        update = broker.order_status(ids)
        self._apply(order_id, update)
        logger.info("order_submitted symbol=%s status=%s", draft.symbol, update.status.value)
        return SubmissionResult(
            submitted=update.status is not OrderStatus.REJECTED,
            status=update.status,
            message=update.message or "submitted",
            broker_ids=ids,
            filled_quantity=update.filled_quantity,
        )

    def refresh(self, order_id: int, ids: BrokerOrderIds) -> OrderUpdate:
        """Fetch and record the latest status (handles partial fills)."""
        if self.broker is None:
            raise OrderSafetyError("IBKR not connected")
        update = self.broker.order_status(ids)
        self._apply(order_id, update)
        return update

    def cancel_remaining(self, order_id: int, ids: BrokerOrderIds) -> OrderUpdate:
        """Cancel the unfilled part of an order; a filled part stays protected by its stop."""
        if self.broker is None:
            raise OrderSafetyError("IBKR not connected")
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
        if self.storage is not None and order_id is not None:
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
