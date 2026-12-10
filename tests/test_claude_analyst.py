"""Tests for the Claude analyst. Every API call is mocked; no network, no credentials."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2 as httpx
import pytest
from pydantic import SecretStr

from trading_assistant.candidates import find_candidates
from trading_assistant.claude_analyst import (
    SYSTEM_PROMPT,
    AnalysisResponse,
    ClaudeAnalyst,
    build_payload,
    cross_check,
    documented_constants,
    extract_numbers,
    flatten_numbers,
    output_schema,
)
from trading_assistant.config import AnthropicSettings
from trading_assistant.data_provider import SyntheticDataProvider

FAKE_KEY = "fake-key-for-tests-0123456789"  # deliberately not key-shaped
SETTINGS = AnthropicSettings(api_key=SecretStr(FAKE_KEY), model="test-model")
PROVIDER = SyntheticDataProvider()
REPORT = find_candidates(PROVIDER, PROVIDER.list_symbols())
PAYLOAD = build_payload(
    REPORT.candidates, data_source="synthetic", bars_ago=REPORT.bars_ago, provider=PROVIDER
)


# --- Fake client ----------------------------------------------------------------


@dataclass
class Block:
    text: str
    type: str = "text"


@dataclass
class FakeResponse:
    content: list[Block]
    stop_reason: str = "end_turn"
    _request_id: str = "req_test"


@dataclass
class FakeMessages:
    replies: list[Any]
    calls: list[dict[str, Any]] = field(default_factory=list)

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@dataclass
class FakeClient:
    messages: FakeMessages


def client_with(*replies: Any) -> FakeClient:
    return FakeClient(FakeMessages(list(replies)))


def reply(obj: Any, stop_reason: str = "end_turn") -> FakeResponse:
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return FakeResponse(content=[Block(text)], stop_reason=stop_reason)


def good_response(payload: dict[str, Any] = PAYLOAD) -> dict[str, Any]:
    """A response that quotes only payload numbers, with correct citations."""
    assessments = []
    for i, item in enumerate(payload["candidates"], start=1):
        entry = item["levels"]["entry"]
        rr = item["levels"]["effective_risk_reward"]
        assessments.append(
            {
                "candidate_id": item["candidate_id"],
                "symbol": item["symbol"],
                "claude_rank": i,
                "summary": f"{item['pattern']} setup; entry {entry} from the signal-bar close.",
                "strengths": ["Rule conditions were met on the signal bar."],
                "weaknesses": [f"Effective reward/risk is {rr}."],
                "risks": ["Gap risk overnight."],
                "conflicting_signals": [],
                "unsuitable_reasons": ["Untested pattern rules."],
                "confidence": "low",
                "cited_numbers": [
                    {"field": "levels.entry", "value": entry},
                    {"field": "levels.effective_risk_reward", "value": rr},
                ],
            }
        )
    return {
        "overview": f"{len(assessments)} candidates reviewed.",
        "assessments": assessments,
        "data_limitations": ["The data is synthetic; results say nothing about real markets."],
    }


def request(status: int, cls: type[anthropic.APIStatusError]) -> anthropic.APIStatusError:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(f"error {FAKE_KEY}", response=httpx.Response(status, request=req), body=None)


# --- Payload ----------------------------------------------------------------------


def test_payload_is_compact_and_python_owned() -> None:
    assert 0 < len(PAYLOAD["candidates"]) <= 5
    item = PAYLOAD["candidates"][0]
    assert item["candidate_id"] == "C1" and item["python_rank"] == 1
    assert set(item["levels"]) >= {"entry", "stop_loss", "target", "risk_reward"}
    assert "relative_volume" in item["score"]["components"]
    assert item["recent_price_volume"]["last_close"] > 0
    assert PAYLOAD["context"]["synthetic_data"] is True
    encoded = json.dumps(PAYLOAD)
    assert len(encoded) < 30_000  # no raw history
    assert "NaN" not in encoded and "Infinity" not in encoded


def test_payload_rounding() -> None:
    for value in flatten_numbers(PAYLOAD).values():
        if abs(value) >= 1000:
            assert value == round(value)
        elif abs(value) >= 1:
            assert value == round(value, 2)


# --- Number extraction ------------------------------------------------------------


def test_extract_numbers_handles_formats() -> None:
    found = {
        lit: (val, tol)
        for lit, val, tol in extract_numbers(
            "Close $9.99, volume 20,158,834 (about 20.2M), RSI 66.6, -2.08%, 1.5x, "
            "on 2026-12-02 at 15:50 for C1, EMA9 vs SMA50"
        )
    }
    assert found["$9.99"][0] == 9.99
    assert found["$9.99"][1] == pytest.approx(0.005)
    assert found["20,158,834"][0] == 20_158_834
    assert found["20.2M"][0] == pytest.approx(20_200_000)
    assert found["-2.08"][0] == 2.08
    assert "2026" not in found and "15" not in found and "1" not in found  # date/time/id
    assert "9" not in found and "50" not in found  # part of EMA9 / SMA50


def test_documented_constants_include_parameters() -> None:
    constants = documented_constants()
    assert {14.0, 20.0, 21.0, 50.0, 70.0, 30.0}.issubset(constants)


# --- Cross-check ------------------------------------------------------------------


def test_good_response_passes_cross_check() -> None:
    assert cross_check(AnalysisResponse.model_validate(good_response()), PAYLOAD) == []


def test_cross_check_flags_invented_numbers() -> None:
    bad = good_response()
    bad["assessments"][0]["summary"] = "Price could reach 123456.78 soon."
    issues = cross_check(AnalysisResponse.model_validate(bad), PAYLOAD)
    assert any("123456.78" in issue for issue in issues)


def test_cross_check_flags_wrong_citations() -> None:
    bad = good_response()
    bad["assessments"][0]["cited_numbers"] = [
        {"field": "levels.entry", "value": 1.23},
        {"field": "levels.made_up", "value": 5.0},
    ]
    issues = cross_check(AnalysisResponse.model_validate(bad), PAYLOAD)
    assert any("cited levels.entry" in i for i in issues)
    assert any("levels.made_up" in i for i in issues)


def test_cross_check_flags_structure() -> None:
    bad = good_response()
    bad["assessments"] = [*bad["assessments"][:-1], bad["assessments"][0]]
    bad["assessments"][0]["symbol"] = "WRONG"
    issues = cross_check(AnalysisResponse.model_validate(bad), PAYLOAD)
    assert any("exactly once" in i for i in issues)
    assert any("does not match" in i for i in issues)


def test_rounded_quotes_are_accepted() -> None:
    ok = good_response()
    rsi = PAYLOAD["candidates"][0]["indicators"]["rsi"]
    ok["assessments"][0]["strengths"] = [f"RSI is about {round(rsi)}."]
    assert cross_check(AnalysisResponse.model_validate(ok), PAYLOAD) == []


# --- Analyst flow -----------------------------------------------------------------


def test_verified_on_first_attempt_and_request_shape() -> None:
    client = client_with(reply(good_response()))
    result = ClaudeAnalyst(SETTINGS, client).analyze(PAYLOAD)
    assert result.status == "verified" and result.attempts == 1
    assert result.request_ids == ("req_test",)
    call = client.messages.calls[0]
    assert call["model"] == "test-model"
    assert call["system"] == SYSTEM_PROMPT
    assert "tools" not in call  # advisory only: Claude gets no tools
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert result.assessment_for("C1") is not None


def test_invalid_json_is_retried_once_then_succeeds() -> None:
    client = client_with(reply("not json at all"), reply(good_response()))
    result = ClaudeAnalyst(SETTINGS, client).analyze(PAYLOAD)
    assert result.status == "verified" and result.attempts == 2
    retry_messages = client.messages.calls[1]["messages"]
    assert retry_messages[-2]["role"] == "assistant"
    assert "failed validation" in retry_messages[-1]["content"]


def test_schema_violation_twice_is_rejected() -> None:
    bad = good_response()
    bad["assessments"][0]["confidence"] = "certain"
    client = client_with(reply(bad), reply(bad))
    result = ClaudeAnalyst(SETTINGS, client).analyze(PAYLOAD)
    assert result.status == "rejected" and result.attempts == 2
    assert any("confidence" in issue for issue in result.issues)
    assert result.assessment_for("C1") is None  # rejected content is never exposed
    assert len(client.messages.calls) == 2  # retried exactly once


def test_hallucinated_number_is_retried_and_rejected() -> None:
    bad = good_response()
    bad["overview"] = "Expected gain 37.5% per trade."
    result = ClaudeAnalyst(SETTINGS, client_with(reply(bad), reply(bad))).analyze(PAYLOAD)
    assert result.status == "rejected"
    assert any("37.5" in issue for issue in result.issues)


def test_extra_fields_rejected() -> None:
    bad = good_response()
    bad["assessments"][0]["new_stop_loss"] = 1.0
    result = ClaudeAnalyst(SETTINGS, client_with(reply(bad), reply(bad))).analyze(PAYLOAD)
    assert result.status == "rejected"


def test_truncated_response_is_retried() -> None:
    client = client_with(reply("{", stop_reason="max_tokens"), reply(good_response()))
    assert ClaudeAnalyst(SETTINGS, client).analyze(PAYLOAD).status == "verified"


def test_refusal_is_reported_without_retry() -> None:
    client = client_with(reply("", stop_reason="refusal"))
    result = ClaudeAnalyst(SETTINGS, client).analyze(PAYLOAD)
    assert result.status == "unavailable" and "declined" in result.issues[0]
    assert len(client.messages.calls) == 1


@pytest.mark.parametrize(
    ("error", "fragment"),
    [
        (request(401, anthropic.AuthenticationError), "authentication failed"),
        (request(403, anthropic.PermissionDeniedError), "permission"),
        (request(404, anthropic.NotFoundError), "model not found"),
        (request(429, anthropic.RateLimitError), "rate limited"),
        (request(400, anthropic.BadRequestError), "rejected by the API"),
        (request(529, anthropic.InternalServerError), "API error (529)"),
        (
            anthropic.APITimeoutError(httpx.Request("POST", "https://api.anthropic.com")),
            "timed out",
        ),
        (
            anthropic.APIConnectionError(
                request=httpx.Request("POST", "https://api.anthropic.com")
            ),
            "network error",
        ),
    ],
)
def test_api_failures_are_unavailable_and_never_leak_the_key(
    error: Exception, fragment: str
) -> None:
    result = ClaudeAnalyst(SETTINGS, client_with(error)).analyze(PAYLOAD)
    assert result.status == "unavailable"
    assert fragment in result.issues[0]
    assert FAKE_KEY not in " ".join(result.issues)
    assert FAKE_KEY not in repr(result)


def test_unconfigured_model_makes_no_call() -> None:
    client = client_with()
    result = ClaudeAnalyst(AnthropicSettings(), client).analyze(PAYLOAD)
    assert result.status == "unavailable" and "ANTHROPIC_MODEL" in result.issues[0]
    assert client.messages.calls == []


def test_empty_payload_makes_no_call() -> None:
    client = client_with()
    empty = build_payload([], data_source="synthetic")
    assert ClaudeAnalyst(SETTINGS, client).analyze(empty).status == "unavailable"
    assert client.messages.calls == []


def test_output_schema_is_strict_object() -> None:
    schema = output_schema()
    assert schema["type"] == "object"
    assert schema.get("additionalProperties") is False
    assert set(schema["required"]) == {"overview", "assessments", "data_limitations"}


def test_numbers_quoted_from_evidence_text_are_accepted() -> None:
    ok = good_response()
    evidence = PAYLOAD["candidates"][0]["evidence"][0]
    ok["assessments"][0]["strengths"] = [f"Evidence: {evidence}"]
    assert cross_check(AnalysisResponse.model_validate(ok), PAYLOAD) == []
