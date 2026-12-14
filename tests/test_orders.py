"""Simulated-order safety tests. Brokers here are in-memory fakes; there is no real broker."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from fakes import FakeBroker
from trading_assistant.config import RiskSettings
from trading_assistant.orders import (
    BrokerOrderIds,
    OrderDraft,
    OrderManager,
    OrderSafetyError,
    OrderStatus,
    OrderUpdate,
)
from trading_assistant.risk_management import (
    AccountState,
    Position,
    TradeProposal,
    assess_trade,
)
from trading_assistant.storage import Storage

ENABLED = True
LIMITS = RiskSettings()
PROPOSAL = TradeProposal(symbol="AAA", entry=50.0, stop_loss=48.0, target=54.0)
SRC = Path(__file__).resolve().parents[1] / "src" / "trading_assistant"


def make_draft() -> OrderDraft:
    return OrderDraft.from_assessment(assess_trade(PROPOSAL, AccountState.flat(LIMITS), LIMITS))


def yes(_prompt: str) -> str:
    return "YES"


def manager(
    broker: FakeBroker | None, enabled: bool = ENABLED, tmp: Path | None = None
) -> tuple[OrderManager, Storage]:
    storage = Storage(tmp / "t.db" if tmp else ":memory:")
    return OrderManager(broker, enabled, LIMITS, storage), storage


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
    mgr, _ = manager(broker, enabled=False)
    result = mgr.submit(make_draft(), yes)
    assert not result.submitted and "disabled" in result.message
    assert "Settings" in result.message
    assert broker.placed == []


def test_no_broker_or_disconnected_blocks_submission() -> None:
    mgr, _ = manager(None)
    assert "no simulated broker" in mgr.submit(make_draft(), yes).message
    broker = FakeBroker(connected_sequence=[False])
    mgr, _ = manager(broker)
    assert "not available" in mgr.submit(make_draft(), yes).message
    assert broker.placed == []


def test_non_simulated_broker_is_always_refused() -> None:
    # No real-broker code path exists; if one were ever added, it is refused.
    broker = FakeBroker(simulated_sequence=[False])
    prompts: list[str] = []

    def record(prompt: str) -> str:
        prompts.append(prompt)
        return "YES"

    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), record)
    assert not result.submitted and "only the in-program simulated broker" in result.message
    assert broker.placed == [] and prompts == []  # refused before even asking


@pytest.mark.parametrize("answer", ["", "yes", "Y", "y", "YES please", "NO", "Yes"])
def test_anything_but_yes_sends_nothing(answer: str) -> None:
    broker = FakeBroker()
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), lambda _p: answer)
    assert not result.submitted and result.status is OrderStatus.DRAFT
    assert broker.placed == []


def test_confirmation_prompt_says_simulated() -> None:
    prompts: list[str] = []

    def record(prompt: str) -> str:
        prompts.append(prompt)
        return "NO"

    mgr, _ = manager(FakeBroker())
    mgr.submit(make_draft(), record)
    assert "SIMULATED" in prompts[0] and "SIM-TEST" in prompts[0] and "YES" in prompts[0]


def test_broker_change_after_confirmation_is_caught() -> None:
    # Checks before the prompt see a simulated broker; the re-check right before
    # placing the order does not.
    broker = FakeBroker(simulated_sequence=[True, True, False])
    mgr, _ = manager(broker)
    result = mgr.submit(make_draft(), yes)
    assert not result.submitted and "immediately before placing" in result.message
    assert broker.placed == []


def test_disconnect_after_confirmation_is_caught() -> None:
    broker = FakeBroker(connected_sequence=[True, True, False])
    mgr, _ = manager(broker)
    assert "immediately before placing" in mgr.submit(make_draft(), yes).message
    assert broker.placed == []


def test_risk_is_rechecked_against_the_simulated_account() -> None:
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
    assert row is not None and row["status"] == "submitted" and row["account_id"] == "SIM-TEST"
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


def test_drafting_uses_simulated_account_state() -> None:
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
    assert "trading_assistant.sim_broker" not in imports


#: Broker SDKs and raw networking modules. None may appear anywhere in the code.
FORBIDDEN_IMPORTS = (
    "ib_async",
    "ib_insync",
    "ibapi",
    "alpaca",
    "tradier",
    "robin_stocks",
    "ccxt",
    "requests",
    "httpx",
    "urllib",
    "http.client",
    "socket",
    "websocket",
    "aiohttp",
)
ALL_MODULES = sorted(p.stem for p in SRC.glob("*.py") if p.stem != "__init__")


@pytest.mark.parametrize("module", ALL_MODULES)
def test_no_broker_or_network_code_anywhere(module: str) -> None:
    for name in imported_modules(module):
        assert not any(name == bad or name.startswith(bad + ".") for bad in FORBIDDEN_IMPORTS), (
            f"{module} imports {name}"
        )


def test_only_the_claude_analyst_talks_to_the_network() -> None:
    users = [m for m in ALL_MODULES if "anthropic" in imported_modules(m)]
    assert users == ["claude_analyst"]


# --- Whole cents and whole shares -----------------------------------------------------------


def test_cent_helpers() -> None:
    from trading_assistant.orders import cent_down, cent_up, is_whole_cents, round_to_cent

    assert round_to_cent(9.4065) == 9.41 and round_to_cent(9.4049) == 9.40
    assert cent_up(100.0001) == 100.01 and cent_down(100.0099) == 100.0
    assert cent_up(100.10) == 100.10 and cent_down(94.905) == 94.90
    assert is_whole_cents(12.5) and not is_whole_cents(12.505)


def test_drafts_must_be_in_whole_cents() -> None:
    with pytest.raises(ValidationError, match="whole cents"):
        OrderDraft.model_validate(make_draft().model_dump() | {"stop_loss": 47.995})


def test_drafting_rounds_levels_to_cents_before_the_risk_check() -> None:
    mgr, _ = manager(FakeBroker())
    proposal = TradeProposal(symbol="AAA", entry=50.004, stop_loss=48.0066, target=54.0049)
    assessment, draft = mgr.draft(proposal)
    assert draft is not None
    assert (draft.entry_price, draft.stop_loss, draft.target) == (50.0, 48.01, 54.0)
    # The risk figures describe the rounded order actually placed.
    assert assessment.proposal.stop_loss == 48.01
    assert isinstance(draft.quantity, int) and draft.quantity == 400


def test_levels_that_collapse_after_rounding_are_refused() -> None:
    mgr, _ = manager(FakeBroker())
    proposal = TradeProposal(symbol="AAA", entry=1.004, stop_loss=1.001, target=1.2)
    with pytest.raises(OrderSafetyError, match="whole cents"):
        mgr.draft(proposal)
