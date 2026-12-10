"""Position sizing and pre-trade risk checks. All calculations are in Python.

Sizing (long trades)::

    risk_per_share   = entry - stop_loss + est_cost_per_share
    risk_budget      = equity x risk_per_trade_pct / 100
    shares_by_risk   = floor(risk_budget / risk_per_share)
    shares_by_stock  = floor(equity x max_position_exposure_pct / 100 / entry)
    shares_by_total  = floor((equity x max_total_exposure_pct / 100 - current_exposure) / entry)
    shares_by_daily  = floor(remaining_daily_loss / risk_per_share)
    quantity         = min(all four)

``remaining_daily_loss`` is deliberately conservative::

    max_daily_loss + today's P&L (negative when losing) - open risk of existing positions

where open risk assumes every existing stop is hit. A new trade therefore cannot
create a worst case beyond the daily limit.

Hard rejections (the trade is not allowed at any size): daily loss limit already
reached, maximum open positions reached, the symbol already held, reward/risk
below the minimum, invalid levels, or a size that rounds to zero shares.

There is intentionally **no** input for analyst confidence (human or Claude):
position size depends only on prices, account state and configured limits.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.config import RiskSettings
from trading_assistant.patterns import PatternResult


class Position(BaseModel):
    """An open long position."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    quantity: int = Field(gt=0)
    entry_price: float = Field(gt=0)
    stop_loss: float = Field(ge=0)
    last_price: float | None = Field(default=None, gt=0)

    @property
    def market_value(self) -> float:
        """Quantity x last price (entry price if no last price)."""
        return self.quantity * (self.last_price or self.entry_price)

    @property
    def open_risk(self) -> float:
        """Loss from the current price to the stop if the stop is hit (0 if stop is above)."""
        price = self.last_price or self.entry_price
        return self.quantity * max(price - self.stop_loss, 0.0)


class AccountState(BaseModel):
    """What the risk checks need to know about the account."""

    model_config = ConfigDict(frozen=True)

    equity: float = Field(gt=0)
    positions: tuple[Position, ...] = ()
    daily_pnl: float = Field(default=0.0, description="Today's realized + unrealized P&L.")

    @classmethod
    def flat(cls, settings: RiskSettings) -> AccountState:
        """An account with the configured equity, no positions and no P&L today."""
        return cls(equity=settings.account_equity)


class TradeProposal(BaseModel):
    """Levels of a proposed long trade (from Python, never from Claude)."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    entry: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    target: float = Field(gt=0)

    @model_validator(mode="after")
    def _long_levels(self) -> TradeProposal:
        if not self.stop_loss < self.entry < self.target:
            raise ValueError("long trade requires stop_loss < entry < target")
        return self

    @classmethod
    def from_pattern(cls, pattern: PatternResult) -> TradeProposal:
        """Use a detected pattern's suggested levels."""
        return cls(
            symbol=pattern.symbol,
            entry=pattern.entry,
            stop_loss=pattern.stop_loss,
            target=pattern.target,
        )


class RiskCheck(BaseModel):
    """One named check and its outcome."""

    model_config = ConfigDict(frozen=True)

    name: str
    passed: bool
    detail: str


class TradeRiskAssessment(BaseModel):
    """Sizing, money at risk and every check, for display before any order."""

    model_config = ConfigDict(frozen=True)

    proposal: TradeProposal
    approved: bool
    quantity: int = Field(ge=0, description="Approved shares; 0 when rejected.")
    sized_quantity: int = Field(ge=0, description="Shares the limits allow, before hard checks.")
    binding_constraint: str
    risk_per_share: float
    reward_per_share: float
    risk_reward: float
    risk_budget: float
    size_caps: dict[str, int]
    position_value: float
    position_pct_of_equity: float
    potential_loss: float
    potential_loss_pct_of_equity: float
    potential_profit: float
    remaining_daily_loss: float
    checks: tuple[RiskCheck, ...]

    @property
    def rejection_reasons(self) -> list[str]:
        """Details of failed checks."""
        return [c.detail for c in self.checks if not c.passed]


class PortfolioExposure(BaseModel):
    """Current exposure and risk of the account."""

    model_config = ConfigDict(frozen=True)

    equity: float
    positions: int
    total_exposure: float
    total_exposure_pct: float
    exposure_by_symbol_pct: dict[str, float]
    open_risk: float
    open_risk_pct: float
    daily_pnl: float
    daily_pnl_pct: float
    remaining_daily_loss: float


def _floor_shares(amount: float, per_share: float) -> int:
    if per_share <= 0 or amount <= 0:
        return 0
    return math.floor(amount / per_share + 1e-9)


def remaining_daily_loss(account: AccountState, limits: RiskSettings) -> float:
    """Loss still allowed today if every open stop is hit (never negative)."""
    max_loss = account.equity * limits.max_daily_loss_pct / 100.0
    open_risk = sum(p.open_risk for p in account.positions)
    return max(max_loss + min(account.daily_pnl, 0.0) - open_risk, 0.0)


def portfolio_exposure(account: AccountState, limits: RiskSettings) -> PortfolioExposure:
    """Summarize exposure, open risk and today's P&L."""
    total = sum(p.market_value for p in account.positions)
    by_symbol: dict[str, float] = {}
    for p in account.positions:
        by_symbol[p.symbol] = by_symbol.get(p.symbol, 0.0) + p.market_value
    open_risk = sum(p.open_risk for p in account.positions)
    eq = account.equity
    return PortfolioExposure(
        equity=eq,
        positions=len(account.positions),
        total_exposure=total,
        total_exposure_pct=total / eq * 100.0,
        exposure_by_symbol_pct={s: v / eq * 100.0 for s, v in sorted(by_symbol.items())},
        open_risk=open_risk,
        open_risk_pct=open_risk / eq * 100.0,
        daily_pnl=account.daily_pnl,
        daily_pnl_pct=account.daily_pnl / eq * 100.0,
        remaining_daily_loss=remaining_daily_loss(account, limits),
    )


def assess_trade(
    proposal: TradeProposal,
    account: AccountState,
    limits: RiskSettings,
    est_cost_per_share: float = 0.0,
) -> TradeRiskAssessment:
    """Size a long trade and run every risk check.

    Args:
        proposal: Entry, stop and target computed by Python.
        account: Current equity, open positions and today's P&L.
        limits: Configured risk limits.
        est_cost_per_share: Estimated round-trip commission and slippage per share;
            added to the risk per share so costs never push a loss over budget.
    """
    if est_cost_per_share < 0:
        raise ValueError("est_cost_per_share must be >= 0")
    eq = account.equity
    entry = proposal.entry
    raw_risk = entry - proposal.stop_loss
    risk_per_share = raw_risk + est_cost_per_share
    reward_per_share = proposal.target - entry - est_cost_per_share
    rr = (proposal.target - entry) / raw_risk

    risk_budget = eq * limits.risk_per_trade_pct / 100.0
    current_exposure = sum(p.market_value for p in account.positions)
    daily_room = remaining_daily_loss(account, limits)
    caps = {
        "risk_per_trade": _floor_shares(risk_budget, risk_per_share),
        "max_exposure_per_stock": _floor_shares(
            eq * limits.max_position_exposure_pct / 100.0, entry
        ),
        "max_total_exposure": _floor_shares(
            eq * limits.max_total_exposure_pct / 100.0 - current_exposure, entry
        ),
        "max_daily_loss": _floor_shares(daily_room, risk_per_share),
    }
    quantity = min(caps.values())
    binding = min(caps, key=lambda k: (caps[k], list(caps).index(k)))

    held = {p.symbol for p in account.positions}
    daily_limit_hit = account.daily_pnl <= -eq * limits.max_daily_loss_pct / 100.0
    checks = (
        RiskCheck(
            name="daily_loss_limit",
            passed=not daily_limit_hit,
            detail=f"today's P&L {account.daily_pnl:,.2f} vs limit "
            f"-{eq * limits.max_daily_loss_pct / 100:,.2f} ({limits.max_daily_loss_pct:g}%)",
        ),
        RiskCheck(
            name="max_open_positions",
            passed=len(account.positions) < limits.max_open_positions,
            detail=f"{len(account.positions)} open of max {limits.max_open_positions}",
        ),
        RiskCheck(
            name="not_already_held",
            passed=proposal.symbol not in held,
            detail=f"{proposal.symbol} is "
            + (
                "already held; adding to positions is not allowed"
                if proposal.symbol in held
                else "not currently held"
            ),
        ),
        RiskCheck(
            name="min_risk_reward",
            passed=rr >= limits.min_risk_reward - 1e-9,
            detail=f"reward/risk {rr:.2f} vs minimum {limits.min_risk_reward:g}",
        ),
        RiskCheck(
            name="positive_size",
            passed=quantity >= 1,
            detail=f"size {quantity} shares (binding cap: {binding})",
        ),
    )
    approved = all(c.passed for c in checks)
    sized = quantity  # money figures use this so a rejected trade still shows its numbers
    potential_loss = sized * risk_per_share
    return TradeRiskAssessment(
        proposal=proposal,
        approved=approved,
        quantity=quantity if approved else 0,
        sized_quantity=sized,
        binding_constraint=binding,
        risk_per_share=risk_per_share,
        reward_per_share=reward_per_share,
        risk_reward=rr,
        risk_budget=risk_budget,
        size_caps=caps,
        position_value=sized * entry,
        position_pct_of_equity=sized * entry / eq * 100.0,
        potential_loss=potential_loss,
        potential_loss_pct_of_equity=potential_loss / eq * 100.0,
        potential_profit=sized * reward_per_share,
        remaining_daily_loss=daily_room,
        checks=checks,
    )


def assess_patterns(
    patterns: Sequence[PatternResult], account: AccountState, limits: RiskSettings
) -> list[TradeRiskAssessment]:
    """Assess several setups independently against the same account state."""
    return [assess_trade(TradeProposal.from_pattern(p), account, limits) for p in patterns]
