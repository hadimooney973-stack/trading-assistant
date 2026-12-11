"""Paper-order safety tests. Every broker is a fake; nothing touches a real account."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from fakes import FakeBroker
from trading_assistant.config import IBKRSettings, RiskSettings
from trading_assistant.orders import (
    BrokerOrderIds,
    OrderDraft,
    OrderManager,
    OrderSafetyError,
    OrderStatus,
    OrderUpdate,
    is_paper_account,
)
from trading_assistant.risk_management import (
    AccountState,
    Position,
    TradeProposal,
    assess_trade,
)
from trading_assistant.storage import Storage

ENABLED = IBKRSettings(enable_orders=True)
LIMITS = RiskSettings()
PROPOSAL = TradeProposal(symbol="AAA", entry=50.0, stop_loss=48.0, target=54.0)
SRC = Path(__file__).resolve().parents[1] / "src" / "trading_assistant"


def make_draft() -> OrderDraft:
    return OrderDraft.from_assessment(assess_trade(PROPOSAL, AccountState.flat(LIMITS), LIMITS))


def yes(_prompt: str) -> str:
    return "YES"


def manager(
    broker: FakeBroker | None, ibkr: IBKRSettings = ENABLED, tmp: Path | None = None
) -> tuple[OrderManager, Storage]:
    storage = Storage(tmp / "t.db" if tmp else ":memory:")
    return OrderManager(broker, ibkr, LIMITS, storage), storage


# --- Paper-account detection -----------------------------------------------------------


@pytest.mark.parametrize(
    ("account", "paper"),
    [
        ("DU1234567", True),
        (" du1234567 ", True),
        ("U12345", False),
        ("DU", False),
        ("", False),
        ("XDU123", False),
        ("F1234567", False),
    ],
)
def test_is_paper_account(account: str, paper: bool) -> None:
    assert is_paper_account(account) is paper


# --- Drafts -------------------------------------------------------------------------------


def test_draft_from_approved_assessment_and_summary() -> None:
    draft = make_draft()
    assert (
        draft.quantity == 400 and draft.entry_price == 50 and draft.max_loss == pytest.approx(800)
    )
    summary = draft.summary()
    for key in (
        "Symbol",
        "Direction",
        "Entry",
        "Stop-loss",
        "Target",
        "Quantity",
        "Estimated maximum loss",
        "Estimated potential profit",
        "Reward/risk",
    ):
        assert key in summary


def test_rejected_assessment_cannot_become_a_draft() -> None:
    bad = assess_trade(
        TradeProposal(symbol="AAA", entry=50, stop_loss=48, target=51),
        AccountState.flat(LIMITS),
        LIMITS,
    )
    with pytest.raises(OrderSafetyError, match="risk check rejected"):
        OrderDraft.from_assessment(bad)


@pytest.mark.parametrize(
    "overrides",
    [{"stop_loss": 51.0}, {"target": 49.0}, {"quantity": 0}, {"direction": "short"}],
)
def test_invalid_drafts_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        OrderDraft.model_validate(make_draft().model_dump() | overrides)


# --- Safety rules ---------------------------------------------------------------------------


def test_orders_disabled_by_default_blocks_submission() -> None:
    broker = FakeBroker()
    mgr, _ = manager(broker, IBKRSettings())
    result = mgr.submit(make_draft(), yes)
    assert not result.submitted and "disabled" in result.message
    assert broker.placed == []


def test_no_broker_or_disconnected_blocks_submission() -> None:
    mgr, _ = manager(None)
    assert "IBKR not connected" in mgr.submit(make_draft(), yes).message
    broker = FakeBroker(connected_sequence=[False])
    mgr, _ = manager(broker)
    assert "not connected" in mgr.submit(make_draft(), yes).message
    assert broker.placed == []


def test_live_account_is_refused() -> None:
    broker = FakeBroker(account_ids=["U12345"])
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), yes)
    assert not result.submitted and "not a paper account" in result.message
    assert broker.placed == []


@pytest.mark.parametrize("answer", ["", "yes", "Y", "y", "YES please", "NO", "Yes"])
def test_anything_but_yes_sends_nothing(answer: str) -> None:
    broker = FakeBroker()
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), lambda _p: answer)
    assert not result.submitted and result.status is OrderStatus.DRAFT
    assert broker.placed == []


def test_confirmation_prompt_names_the_paper_account() -> None:
    prompts: list[str] = []

    def record(prompt: str) -> str:
        prompts.append(prompt)
        return "NO"

    mgr, _ = manager(FakeBroker())
    mgr.submit(make_draft(), record)
    assert "DU1234567" in prompts[0] and "YES" in prompts[0]


def test_account_switch_after_confirmation_is_caught() -> None:
    # Checks before the prompt see a paper account; the re-check right before
    # placing the order sees a live one.
    broker = FakeBroker(account_ids=["DU1", "DU1", "U999"])
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), yes)
    assert not result.submitted and "immediately before submission" in result.message
    assert broker.placed == []


def test_disconnect_after_confirmation_is_caught() -> None:
    broker = FakeBroker(connected_sequence=[True, True, False])
    mgr, _ = manager(broker)
    assert "immediately before submission" in mgr.submit(make_draft(), yes).message
    assert broker.placed == []


def test_risk_is_rechecked_against_the_live_account() -> None:
    broker = FakeBroker(daily_pnl=-3_000)  # daily loss limit already hit
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), yes)
    assert "risk re-check failed" in result.message and broker.placed == []


def test_quantity_above_current_limit_is_refused() -> None:
    held = Position(symbol="BBB", quantity=900, entry_price=100, stop_loss=99.9)
    broker = FakeBroker(positions=(held,))  # only 10,000 of exposure left -> 200 shares
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), yes)  # draft has 400 shares
    assert "exceeds the 200 shares" in result.message and broker.placed == []


# --- Submission and tracking --------------------------------------------------------------


def test_successful_submission_is_recorded(tmp_path: Path) -> None:
    broker = FakeBroker()
    mgr, storage = manager(broker, tmp=tmp_path)
    draft = make_draft()
    order_id = storage.save_order(draft, OrderStatus.DRAFT, "draft created")
    result = mgr.submit(draft, yes, order_id)
    assert result.submitted and result.status is OrderStatus.SUBMITTED
    assert broker.placed == [draft]
    row = storage.get_order(order_id)
    assert row is not None and row["status"] == "submitted" and row["account_id"] == "DU1234567"
    assert [e["status"] for e in storage.order_events(order_id)] == ["draft", "submitted"]


def test_broker_rejection_is_recorded() -> None:
    broker = FakeBroker(reject_with="insufficient buying power")
    mgr, storage = manager(broker)
    draft = make_draft()
    order_id = storage.save_order(draft, OrderStatus.DRAFT, "draft created")
    result = mgr.submit(draft, yes, order_id)
    assert result.status is OrderStatus.REJECTED and "insufficient buying power" in result.message
    assert storage.get_order(order_id)["status"] == "rejected"  # type: ignore[index]


def test_partial_fill_refresh_and_cancel_remaining() -> None:
    broker = FakeBroker(
        statuses=[
            OrderUpdate(
                status=OrderStatus.PARTIALLY_FILLED,
                filled_quantity=150,
                avg_fill_price=50.01,
                message="partial",
            ),
            OrderUpdate(
                status=OrderStatus.PARTIALLY_FILLED,
                filled_quantity=250,
                avg_fill_price=50.02,
                message="partial",
            ),
            OrderUpdate(
                status=OrderStatus.CANCELLED,
                filled_quantity=250,
                avg_fill_price=50.02,
                message="remainder cancelled",
            ),
        ]
    )
    mgr, storage = manager(broker)
    draft = make_draft()
    order_id = storage.save_order(draft, OrderStatus.DRAFT, "draft created")
    result = mgr.submit(draft, yes, order_id)
    assert result.status is OrderStatus.PARTIALLY_FILLED and result.filled_quantity == 150
    assert result.broker_ids is not None
    assert mgr.refresh(order_id, result.broker_ids).filled_quantity == 250
    final = mgr.cancel_remaining(order_id, result.broker_ids)
    assert final.status is OrderStatus.CANCELLED and broker.cancelled == [result.broker_ids]
    row = storage.get_order(order_id)
    assert row is not None and row["filled_quantity"] == 250 and row["avg_fill_price"] == 50.02
    assert [e["filled_quantity"] for e in storage.order_events(order_id)] == [0, 150, 250, 250]


def test_refresh_without_broker_raises() -> None:
    mgr, _ = manager(None)
    with pytest.raises(OrderSafetyError):
        mgr.refresh(1, make_draft_ids())


def make_draft_ids() -> BrokerOrderIds:
    return BrokerOrderIds(parent_id="P", stop_id="S", target_id="T")


def test_drafting_uses_live_account_state() -> None:
    broker = FakeBroker(equity=50_000)
    mgr, _ = manager(broker)
    assessment, draft = mgr.draft(PROPOSAL)
    assert draft is not None and draft.quantity == 200  # 20% of 50,000 / 50
    assert assessment.risk_budget == pytest.approx(500)


# --- Architecture guarantees ----------------------------------------------------------------


def imported_modules(module: str) -> set[str]:
    """Every module imported by ``trading_assistant/<module>.py`` (parsed, not grepped)."""
    tree = ast.parse((SRC / f"{module}.py").read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_claude_analyst_cannot_reach_orders() -> None:
    imports = imported_modules("claude_analyst")
    assert "trading_assistant.orders" not in imports
    assert not any("ib_async" in name for name in imports)


@pytest.mark.parametrize(
    "module",
    [
        "indicators",
        "patterns",
        "scoring",
        "risk_management",
        "backtesting",
        "research",
        "claude_analyst",
        "orders",
        "storage",
        "scanner",
        "data_provider",
        "candidates",
    ],
)
def test_core_modules_do_not_import_ibkr(module: str) -> None:
    assert not any("ib_async" in name for name in imported_modules(module))
