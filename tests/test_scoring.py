"""Tests for transparent scoring, ranking, and the candidate pipeline."""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from trading_assistant.candidates import (
    CandidateConfig,
    analyze_symbol,
    find_candidates,
    result_key,
)
from trading_assistant.data_provider import BarSize, CSVDataProvider, SyntheticDataProvider
from trading_assistant.patterns import PatternName, PatternResult
from trading_assistant.scoring import (
    CURVES,
    HistoricalPerformance,
    ScoringConfig,
    ScoringInput,
    ScoringWeights,
    curve_score,
    effective_risk_reward,
    overhead_level,
    rank_candidates,
    score_candidate,
)

BASE_INDICATORS = {
    "close": 100.0,
    "atr": 2.0,
    "rsi": 65.0,
    "relative_volume": 2.0,
    "hist_vol": 0.5,
    "sma_20": 98.0,
    "sma_50": 96.0,
    "resistance": 99.0,
}


def setup(
    symbol: str = "AAA", indicators: dict[str, float] | None = None, **kw: object
) -> PatternResult:
    fields: dict[str, object] = {
        "symbol": symbol,
        "pattern": PatternName.BREAKOUT,
        "timeframe": BarSize.DAY_1,
        "detected_at": datetime(2026, 1, 5),
        "trigger_price": 99.0,
        "entry": 100.0,
        "stop_loss": 98.0,
        "target": 104.0,
        "indicators": BASE_INDICATORS if indicators is None else indicators,
    }
    fields.update(kw)
    return PatternResult.model_validate(fields)


# --- Curves -------------------------------------------------------------------


def test_curve_interpolates_and_clamps() -> None:
    assert curve_score("relative_volume", 1.5) == pytest.approx(30.0)
    assert curve_score("relative_volume", 0.2) == 0.0
    assert curve_score("relative_volume", 10.0) == 100.0
    assert curve_score("momentum", 65.0) == pytest.approx(95.0)
    assert curve_score("momentum", 95.0) == 20.0  # overextended stays penalized


def test_curves_are_well_formed() -> None:
    for name, points in CURVES.items():
        xs = [p[0] for p in points]
        assert xs == sorted(xs), name
        assert all(0 <= p[1] <= 100 for p in points), name


# --- Components ---------------------------------------------------------------


def test_component_raw_values() -> None:
    scored = score_candidate(ScoringInput(pattern=setup(), avg_dollar_volume=1e8))
    assert len(scored.components) == 10
    raw = {c.name: c.raw_value for c in scored.components}
    assert raw["relative_volume"] == 2.0
    # ((98 - 96) / 2 + (100 - 96) / 2) / 2 = 1.5
    assert raw["trend_strength"] == pytest.approx(1.5)
    assert raw["momentum"] == 65.0
    assert raw["liquidity"] == pytest.approx(8.0)
    assert raw["risk_reward"] == pytest.approx(2.0)


def test_unavailable_components_are_excluded_and_weights_renormalized() -> None:
    scored = score_candidate(ScoringInput(pattern=setup()))
    unavailable = {c.name for c in scored.components if not c.available}
    assert unavailable == {"vwap_distance", "liquidity", "spread", "historical_performance"}
    for c in scored.components:
        if not c.available:
            assert c.score is None and c.raw_value is None
            assert "unavailable" in c.explanation
    used = [c for c in scored.components if c.available]
    expected = sum(c.weight * (c.score or 0) for c in used) / sum(c.weight for c in used)
    assert scored.total_score == pytest.approx(expected, abs=1e-3)


def test_single_weight_gives_that_component_score() -> None:
    weights = ScoringWeights(
        **{name: 0.0 for name in ScoringWeights.model_fields} | {"momentum": 1.0}
    )
    scored = score_candidate(ScoringInput(pattern=setup()), ScoringConfig(weights=weights))
    assert scored.total_score == pytest.approx(curve_score("momentum", 65.0))


def test_all_zero_weights_rejected() -> None:
    with pytest.raises(ValidationError):
        ScoringWeights(**{name: 0.0 for name in ScoringWeights.model_fields})


def test_vwap_component_for_intraday() -> None:
    indicators = {**BASE_INDICATORS, "vwap": 99.5}
    scored = score_candidate(ScoringInput(pattern=setup(indicators=indicators)))
    vwap = scored.component("vwap_distance")
    assert vwap.available and vwap.raw_value == pytest.approx(0.25)
    assert vwap.score == pytest.approx(100.0)


def test_effective_risk_reward_capped_by_overhead_resistance() -> None:
    blocked = setup(indicators={**BASE_INDICATORS, "resistance": 101.0, "swing_high": 103.0})
    assert overhead_level(blocked) == 101.0
    assert effective_risk_reward(blocked) == pytest.approx(0.5)  # (101 - 100) / 2
    open_sky = setup()  # resistance 99 is below entry
    assert overhead_level(open_sky) is None
    assert effective_risk_reward(open_sky) == pytest.approx(2.0)
    room = score_candidate(ScoringInput(pattern=blocked)).component("support_resistance")
    assert room.raw_value == pytest.approx(0.5)  # 1.0 / ATR 2.0


def test_historical_performance_needs_enough_trades() -> None:
    few = HistoricalPerformance(trades=10, expectancy_r=0.4, win_rate=0.5)
    many = HistoricalPerformance(trades=50, expectancy_r=0.25, win_rate=0.5)
    assert (
        not score_candidate(ScoringInput(pattern=setup(), historical=few))
        .component("historical_performance")
        .available
    )
    comp = score_candidate(ScoringInput(pattern=setup(), historical=many)).component(
        "historical_performance"
    )
    assert comp.available and comp.score == pytest.approx(80.0)


def test_spread_component_when_supplied() -> None:
    comp = score_candidate(ScoringInput(pattern=setup(), spread_pct=0.1)).component("spread")
    assert comp.available and comp.score == pytest.approx(70.0)


def test_higher_relative_volume_never_lowers_score() -> None:
    totals = [
        score_candidate(
            ScoringInput(pattern=setup(indicators={**BASE_INDICATORS, "relative_volume": rv}))
        ).total_score
        for rv in (0.5, 1.0, 1.5, 2.5, 4.0)
    ]
    assert totals == sorted(totals)


def test_missing_indicators_do_not_crash() -> None:
    scored = score_candidate(ScoringInput(pattern=setup(indicators={})))
    assert 0 <= scored.total_score <= 100
    assert not scored.component("trend_strength").available


# --- Ranking ------------------------------------------------------------------


def test_ranking_order_and_ties() -> None:
    weak = setup("WEAK", indicators={**BASE_INDICATORS, "relative_volume": 1.0, "rsi": 40.0})
    strong = setup("STRONG")
    twin_b = setup("BBB")
    twin_a = setup("AAA")
    ranked = rank_candidates([ScoringInput(pattern=p) for p in (weak, twin_b, strong, twin_a)])
    assert [c.rank for c in ranked] == [1, 2, 3, 4]
    assert ranked[-1].symbol == "WEAK"
    # Identical scores fall back to symbol order.
    assert [c.symbol for c in ranked[:3]] == ["AAA", "BBB", "STRONG"]
    scores = [c.total_score for c in ranked]
    assert scores == sorted(scores, reverse=True)


# --- Candidate pipeline -------------------------------------------------------


def test_find_candidates_on_synthetic_data() -> None:
    provider = SyntheticDataProvider()
    cfg = CandidateConfig()
    report = find_candidates(provider, provider.list_symbols(), cfg)
    assert report.candidates, "synthetic data should produce some recent setups"
    assert [c.rank for c in report.candidates] == list(range(1, len(report.candidates) + 1))
    for c in report.candidates:
        age = report.bars_ago[result_key(c.pattern)]
        limit = (
            cfg.daily_recent_bars
            if c.pattern.timeframe is BarSize.DAY_1
            else (cfg.intraday_recent_bars)
        )
        assert 0 <= age < limit
        assert c.component("liquidity").available
        assert not math.isnan(c.total_score)


def test_find_candidates_only_uses_scan_eligible_symbols() -> None:
    provider = SyntheticDataProvider()
    strict = CandidateConfig(
        scan=CandidateConfig().scan.model_copy(update={"min_price": 1e6, "max_price": 2e6})
    )
    report = find_candidates(provider, provider.list_symbols(), strict)
    assert report.candidates == ()
    assert len(report.scan.rejected) == len(provider.list_symbols())


def test_analyze_symbol_notes_missing_intraday(tmp_path: Path) -> None:
    sample = Path(__file__).resolve().parents[1] / "data" / "sample" / "ALPHA_1d.csv"
    (tmp_path / "ALPHA_1d.csv").write_text(sample.read_text())
    analysis = analyze_symbol(CSVDataProvider(tmp_path), "ALPHA")
    assert analysis.last_daily_close is not None
    assert any("intraday patterns skipped" in note for note in analysis.notes)
    assert all(c.pattern.timeframe is BarSize.DAY_1 for c in analysis.scored)


def test_analyze_symbol_normalizes_symbol() -> None:
    analysis = analyze_symbol(SyntheticDataProvider(), "golf")
    assert analysis.symbol == "GOLF"
    assert all(c.symbol == "GOLF" for c in analysis.scored)
