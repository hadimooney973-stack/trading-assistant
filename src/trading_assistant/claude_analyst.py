"""Claude as an advisory analyst: explains and critiques Python's ranked setups.

Safety design (CLAUDE.md section 3):

* **Advisory only.** No tools are passed to the model, so it cannot act; it can
  only return text. Nothing in this module touches orders.
* **Python owns every number.** The payload contains only values computed in
  Python, including derived percentages, so Claude never needs to calculate.
  Claude's text cannot change entry, stop, target, score, rank or position size,
  and its confidence label is never used by any calculation.
* **Validated output.** The response must be schema-constrained JSON, valid
  against :class:`AnalysisResponse` (Pydantic), structurally consistent with the
  request, and pass a numeric cross-check:

  - every ``cited_numbers`` entry must name a real payload field and match its
    value at the precision Claude wrote;
  - every number in the free text must match a payload value, a documented
    parameter, a small count (0-10) or a year.

  On any failure the request is retried **once** with the list of problems. If it
  fails again, the analysis is marked ``rejected`` and only Python's results are
  shown.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, Protocol, cast

import anthropic
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_assistant.config import AnthropicSettings
from trading_assistant.data_provider import DataError, MarketDataProvider
from trading_assistant.indicators import IndicatorConfig
from trading_assistant.patterns import PatternConfig
from trading_assistant.scoring import CURVES, ScoredCandidate, ScoringConfig, overhead_level

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 5
MAX_TOKENS = 16_000
REQUEST_TIMEOUT_SECONDS = 180.0
SDK_MAX_RETRIES = 2

# --- Response schema ------------------------------------------------------------


class CitedNumber(BaseModel):
    """A number Claude used, with the payload field it came from."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="Dotted payload path, e.g. 'levels.entry' or 'indicators.rsi'.")
    value: float


class CandidateAssessment(BaseModel):
    """Claude's qualitative assessment of one supplied candidate."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    symbol: str
    claude_rank: int = Field(ge=1, description="Claude's subjective order; 1 = most interesting.")
    summary: str = Field(min_length=1, max_length=1200)
    strengths: list[str] = Field(max_length=6)
    weaknesses: list[str] = Field(max_length=6)
    risks: list[str] = Field(max_length=6)
    conflicting_signals: list[str] = Field(max_length=6)
    unsuitable_reasons: list[str] = Field(max_length=6)
    confidence: Literal["low", "medium", "high"] = Field(
        description="Subjective; never used for position sizing or ranking."
    )
    cited_numbers: list[CitedNumber] = Field(max_length=30)


class AnalysisResponse(BaseModel):
    """The full JSON object Claude must return."""

    model_config = ConfigDict(extra="forbid")

    overview: str = Field(min_length=1, max_length=2000)
    assessments: list[CandidateAssessment]
    data_limitations: list[str] = Field(max_length=8)


# --- Result ---------------------------------------------------------------------

AnalysisStatus = Literal["verified", "rejected", "unavailable"]


class ClaudeAnalysis(BaseModel):
    """Outcome of an analysis request. Only ``verified`` content is shown as analysis."""

    model_config = ConfigDict(frozen=True)

    status: AnalysisStatus
    model: str | None = None
    response: AnalysisResponse | None = None
    issues: tuple[str, ...] = ()
    attempts: int = 0
    request_ids: tuple[str, ...] = ()
    payload: dict[str, Any] | None = None

    def assessment_for(self, candidate_id: str) -> CandidateAssessment | None:
        """The verified assessment for one candidate, if any."""
        if self.status != "verified" or self.response is None:
            return None
        return next((a for a in self.response.assessments if a.candidate_id == candidate_id), None)


# --- Client protocol (lets tests inject a fake) ---------------------------------


class _Messages(Protocol):
    def create(self, **kwargs: Any) -> Any: ...


class MessagesClient(Protocol):
    """The subset of ``anthropic.Anthropic`` this module uses."""

    @property
    def messages(self) -> _Messages: ...


# --- Payload --------------------------------------------------------------------


def _round(value: float) -> float:
    """Round for display: 0 dp >= 1000, 2 dp >= 1, else 4 dp."""
    magnitude = abs(value)
    if magnitude >= 1000:
        return float(round(value))
    if magnitude >= 1:
        return round(value, 2)
    return round(value, 4)


def _clean(obj: Any) -> Any:
    """Round floats recursively and drop non-finite numbers."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return _round(obj) if math.isfinite(obj) else None
    if isinstance(obj, int):
        return obj
    if isinstance(obj, Mapping):
        out = {str(k): _clean(v) for k, v in obj.items()}
        return {k: v for k, v in out.items() if v is not None}
    if isinstance(obj, list | tuple):
        return [_clean(v) for v in obj]
    return obj


def _pct(a: float, b: float) -> float | None:
    return (a / b - 1.0) * 100.0 if b else None


def price_volume_summary(daily: pd.DataFrame) -> dict[str, float]:
    """Short recent price/volume summary from daily bars (no raw history)."""
    close = daily["close"]
    volume = daily["volume"]
    summary: dict[str, float] = {"last_close": float(close.iloc[-1])}
    for days in (1, 5, 20):
        if len(close) > days:
            change = _pct(float(close.iloc[-1]), float(close.iloc[-1 - days]))
            if change is not None:
                summary[f"change_{days}d_pct"] = change
    tail = daily.iloc[-20:]
    summary["high_20d"] = float(tail["high"].max())
    summary["low_20d"] = float(tail["low"].min())
    summary["last_volume"] = float(volume.iloc[-1])
    if len(volume) > 20:
        summary["avg_volume_20d"] = float(volume.iloc[-21:-1].mean())
    return summary


def _candidate_payload(
    candidate_id: str, c: ScoredCandidate, bars_ago: int | None, summary: dict[str, float] | None
) -> dict[str, Any]:
    p = c.pattern
    ind = dict(p.indicators)
    derived: dict[str, float | None] = {
        "stop_distance_pct": (p.entry - p.stop_loss) / p.entry * 100.0,
        "target_distance_pct": (p.target - p.entry) / p.entry * 100.0,
    }
    for key, name in (
        ("sma_20", "close_vs_sma20_pct"),
        ("sma_50", "close_vs_sma50_pct"),
        ("vwap", "close_vs_vwap_pct"),
    ):
        if key in ind:
            derived[name] = _pct(p.entry, ind[key])
    level = overhead_level(p)
    if level is not None:
        derived["overhead_level"] = level
        derived["distance_to_overhead_pct"] = _pct(level, p.entry)
    if "hist_vol" in ind:
        ind["hist_vol_pct"] = ind.pop("hist_vol") * 100.0
    if "atr" in ind and p.entry:
        derived["atr_pct_of_price"] = ind["atr"] / p.entry * 100.0
    return {
        "candidate_id": candidate_id,
        "python_rank": c.rank,
        "symbol": p.symbol,
        "pattern": p.pattern.value,
        "timeframe": p.timeframe.value,
        "signal_bar": pd.Timestamp(p.detected_at).isoformat(),
        "bars_ago": bars_ago,
        "levels": {
            "trigger": p.trigger_price,
            "entry": p.entry,
            "stop_loss": p.stop_loss,
            "target": p.target,
            "risk_per_share": p.risk_per_share,
            "reward_per_share": p.reward_per_share,
            "risk_reward": p.risk_reward,
            "effective_risk_reward": c.effective_risk_reward,
        },
        "score": {
            "total": c.total_score,
            "components": {
                comp.name: {"raw": comp.raw_value, "score": comp.score, "weight": comp.weight}
                if comp.available
                else {"available": False}
                for comp in c.components
            },
        },
        "indicators": ind,
        "derived": {k: v for k, v in derived.items() if v is not None},
        "confidence_inputs": dict(p.confidence_inputs),
        "evidence": list(p.evidence),
        "recent_price_volume": summary or {},
    }


def build_payload(
    candidates: Sequence[ScoredCandidate],
    *,
    data_source: str,
    bars_ago: Mapping[str, int] | None = None,
    provider: MarketDataProvider | None = None,
    max_candidates: int = MAX_CANDIDATES,
) -> dict[str, Any]:
    """Build the compact, rounded payload sent to Claude.

    ``bars_ago`` is keyed by :func:`trading_assistant.candidates.result_key`.
    """
    from trading_assistant.candidates import result_key  # local: avoids an import cycle

    selected = list(candidates)[:max_candidates]
    summaries: dict[str, dict[str, float]] = {}
    if provider is not None:
        for symbol in {c.symbol for c in selected}:
            try:
                summaries[symbol] = price_volume_summary(provider.get_daily_bars(symbol))
            except DataError as exc:
                logger.warning("payload_summary_skipped symbol=%s reason=%s", symbol, exc)
    items = [
        _candidate_payload(
            f"C{i}",
            c,
            (bars_ago or {}).get(result_key(c.pattern)),
            summaries.get(c.symbol),
        )
        for i, c in enumerate(selected, start=1)
    ]
    payload = {
        "context": {
            "data_source": data_source,
            "synthetic_data": data_source == "synthetic",
            "candidates_supplied": len(items),
            "ranking_note": "python_rank and score are authoritative and final.",
            "score_note": "Scores are 0-100 heuristics, not probabilities.",
        },
        "candidates": items,
    }
    cleaned: dict[str, Any] = _clean(payload)
    return cleaned


# --- Numeric cross-check --------------------------------------------------------


def flatten_numbers(obj: Any, prefix: str = "") -> dict[str, float]:
    """Map dotted paths to every numeric leaf (booleans excluded)."""
    out: dict[str, float] = {}
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            out.update(flatten_numbers(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            out.update(flatten_numbers(value, f"{prefix}.{i}"))
    elif isinstance(obj, int | float) and not isinstance(obj, bool):
        out[prefix] = float(obj)
    return out


def documented_constants() -> frozenset[float]:
    """Parameter values Claude may mention (windows, thresholds, curve points, RSI bands)."""
    values: set[float] = {30.0, 70.0, 100.0}
    for model in (IndicatorConfig(), PatternConfig(), ScoringConfig()):
        values.update(v for v in flatten_numbers(model.model_dump(mode="json")).values())
    for points in CURVES.values():
        for x, y in points:
            values.update({x, y})
    return frozenset(values)


_STRIP_PATTERNS = (
    re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2})?)?"),
    re.compile(r"\b\d{1,2}:\d{2}\b"),
    re.compile(r"\bC\d+\b"),
)
_NUMBER = re.compile(
    r"(?<![\w.])[-+]?\$?(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?"
    r"(?:\s?(?P<suffix>[kKmMbB])(?![A-Za-z]))?"
)
_MULTIPLIERS = {"k": 1e3, "m": 1e6, "b": 1e9}


def extract_numbers(text: str) -> list[tuple[str, float, float]]:
    """Return (literal, value, tolerance) for each number written in ``text``.

    Tolerance is half a unit of the last written digit (scaled by K/M/B), so
    "66.6" matches 66.62 and "20M" matches 20,158,834, but "21" does not
    match 20.1.
    """
    for pattern in _STRIP_PATTERNS:
        text = pattern.sub(" ", text)
    found = []
    for match in _NUMBER.finditer(text):
        whole = match.group("int").replace(",", "")
        frac = match.group("frac") or ""
        suffix = (match.group("suffix") or "").lower()
        scale = _MULTIPLIERS.get(suffix, 1.0)
        value = float(f"{whole}.{frac}" if frac else whole) * scale
        tolerance = 0.5 * 10 ** (-len(frac)) * scale + 1e-9
        found.append((match.group(0).strip(), value, tolerance))
    return found


def text_numbers(obj: Any) -> list[float]:
    """Numbers written inside the payload's own strings (e.g. evidence lines)."""
    if isinstance(obj, str):
        return [value for _, value, _ in extract_numbers(obj)]
    if isinstance(obj, Mapping):
        return [v for value in obj.values() for v in text_numbers(value)]
    if isinstance(obj, list):
        return [v for value in obj for v in text_numbers(value)]
    return []


def _matches(value: float, tolerance: float, allowed: Iterable[float]) -> bool:
    return any(abs(value - abs(a)) <= tolerance for a in allowed)


def _is_free_number(value: float) -> bool:
    return (value <= 10 and value == int(value)) or (2000 <= value <= 2100 and value == int(value))


def cross_check(response: AnalysisResponse, payload: Mapping[str, Any]) -> list[str]:
    """Return every structural or numeric inconsistency (empty list = verified)."""
    issues: list[str] = []
    items = {item["candidate_id"]: item for item in payload["candidates"]}
    seen = [a.candidate_id for a in response.assessments]
    if sorted(seen) != sorted(items):
        issues.append(
            f"assessments must cover each candidate_id exactly once; expected {sorted(items)}, "
            f"got {seen}"
        )
    ranks = sorted(a.claude_rank for a in response.assessments)
    if ranks != list(range(1, len(response.assessments) + 1)):
        issues.append("claude_rank values must be 1..N with no gaps or repeats")

    context_numbers = flatten_numbers(payload["context"])
    constants = documented_constants()
    all_numbers = [
        v for item in items.values() for v in [*flatten_numbers(item).values(), *text_numbers(item)]
    ]

    def check_text(label: str, text: str, allowed: list[float]) -> None:
        for literal, value, tol in extract_numbers(text):
            if _is_free_number(value):
                continue
            if _matches(value, tol, allowed) or _matches(value, tol, constants):
                continue
            issues.append(f"{label}: number {literal!r} does not appear in the supplied data")

    for a in response.assessments:
        item = items.get(a.candidate_id)
        if item is None:
            continue
        if a.symbol.upper() != item["symbol"]:
            issues.append(
                f"{a.candidate_id}: symbol {a.symbol!r} does not match {item['symbol']!r}"
            )
        flat = flatten_numbers(item)
        allowed = [*flat.values(), *text_numbers(item), *context_numbers.values()]
        for cited in a.cited_numbers:
            if cited.field not in flat:
                issues.append(
                    f"{a.candidate_id}: cited field {cited.field!r} is not in the payload"
                )
                continue
            _, _, tol = (extract_numbers(repr(cited.value)) or [("", cited.value, 1e-9)])[0]
            if abs(abs(cited.value) - abs(flat[cited.field])) > max(tol, 1e-6):
                issues.append(
                    f"{a.candidate_id}: cited {cited.field}={cited.value} but the payload "
                    f"has {flat[cited.field]}"
                )
        texts = [
            a.summary,
            *a.strengths,
            *a.weaknesses,
            *a.risks,
            *a.conflicting_signals,
            *a.unsuitable_reasons,
        ]
        for text in texts:
            check_text(a.candidate_id, text, allowed)
    for text in [response.overview, *response.data_limitations]:
        check_text("overview", text, all_numbers + list(context_numbers.values()))
    return issues


# --- Prompt ---------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a skeptical trading-research analyst reviewing setups that a Python \
quantitative engine has already detected, measured, scored and ranked. This is \
an educational paper-trading project; nothing you write is financial advice.

Your job, for each supplied candidate:
- Explain the setup in plain language using the evidence provided.
- Identify weaknesses, risks and conflicting indicators (for example a breakout \
on weak relative volume, RSI near overextended levels, nearby overhead \
resistance, low effective reward/risk, stale signals with a high bars_ago).
- Explain why the candidate may be unsuitable.
- Give your own subjective order of the candidates (claude_rank) and a \
subjective confidence label.

Hard rules:
1. Use only the numbers in the supplied JSON. Never calculate, estimate or \
invent a number. If a figure you want is not supplied, describe it in words.
2. When you mention a number, copy it from the payload (rounding to fewer \
decimals is fine) and list it in cited_numbers with its dotted path within the \
candidate object, e.g. "levels.entry", "indicators.rsi", "derived.close_vs_vwap_pct", \
"score.components.relative_volume.raw", "recent_price_volume.change_5d_pct".
3. Do not propose different entry, stop-loss, target, position size, score or \
rank. python_rank and the score are final; your claude_rank is only your \
qualitative view.
4. Do not tell the user to buy or sell. Do not claim a setup is likely to be \
profitable; scores are heuristics, not probabilities.
5. If context.synthetic_data is true, say in data_limitations that the data is \
synthetic and results say nothing about real markets.
6. Return only the JSON object required by the output schema, covering every \
candidate_id exactly once.
"""


def _user_message(payload: Mapping[str, Any]) -> str:
    return "Review these candidates. Payload (JSON):\n" + json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    )


def _retry_message(problems: Sequence[str]) -> str:
    listed = "\n".join(f"- {p}" for p in problems[:25])
    return (
        "Your previous response failed validation:\n"
        f"{listed}\n"
        "Return a corrected JSON object. Use only numbers present in the payload, "
        "cite each with its exact field path, and cover every candidate_id once."
    )


# --- Analyst --------------------------------------------------------------------


def output_schema() -> dict[str, Any]:
    """The JSON schema sent as ``output_config.format`` (constraints moved to descriptions)."""
    schema: dict[str, Any] = anthropic.transform_schema(AnalysisResponse)
    return schema


class ClaudeAnalyst:
    """Sends ranked candidates to Claude and returns validated, cross-checked analysis."""

    def __init__(self, settings: AnthropicSettings, client: MessagesClient | None = None) -> None:
        self.settings = settings
        self._client = client

    @property
    def available(self) -> bool:
        """True when a model is configured (credentials are resolved by the SDK)."""
        return self.settings.model is not None

    def _get_client(self) -> MessagesClient:
        if self._client is None:
            api_key = self.settings.api_key.get_secret_value() if self.settings.api_key else None
            # Without an explicit key the SDK resolves credentials itself
            # (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile).
            real = anthropic.Anthropic(
                api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=SDK_MAX_RETRIES
            )
            # The SDK client satisfies the protocol at runtime; its precise keyword-only
            # signature is narrower than the protocol's **kwargs, hence the cast.
            self._client = cast(MessagesClient, real)
        return self._client

    def analyze(self, payload: dict[str, Any]) -> ClaudeAnalysis:
        """Request an analysis of ``payload`` (from :func:`build_payload`)."""
        if not self.available or self.settings.model is None:
            return ClaudeAnalysis(
                status="unavailable",
                issues=("ANTHROPIC_MODEL is not set; see .env.example",),
                payload=payload,
            )
        if not payload.get("candidates"):
            return ClaudeAnalysis(
                status="unavailable", issues=("no candidates to analyze",), payload=payload
            )
        model = self.settings.model
        messages: list[dict[str, Any]] = [{"role": "user", "content": _user_message(payload)}]
        request_ids: list[str] = []
        problems: list[str] = []
        for attempt in (1, 2):
            try:
                raw_text, request_id, stop_reason = self._call(model, messages)
            except _UnavailableError as exc:
                return ClaudeAnalysis(
                    status="unavailable",
                    model=model,
                    issues=(str(exc),),
                    attempts=attempt,
                    request_ids=tuple(request_ids),
                    payload=payload,
                )
            if request_id:
                request_ids.append(request_id)
            problems = []
            parsed: AnalysisResponse | None = None
            if stop_reason == "refusal":
                return ClaudeAnalysis(
                    status="unavailable",
                    model=model,
                    issues=("Claude declined to answer this request",),
                    attempts=attempt,
                    request_ids=tuple(request_ids),
                    payload=payload,
                )
            if stop_reason == "max_tokens":
                problems.append("response was truncated (max_tokens); be more concise")
            else:
                try:
                    parsed = AnalysisResponse.model_validate_json(raw_text)
                except ValidationError as exc:
                    problems += [
                        f"schema: {'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                        for e in exc.errors(include_input=False, include_url=False)
                    ]
            if parsed is not None:
                problems += cross_check(parsed, payload)
            logger.info(
                "claude_analysis_attempt attempt=%d request_id=%s problems=%d",
                attempt,
                request_id,
                len(problems),
            )
            if parsed is not None and not problems:
                return ClaudeAnalysis(
                    status="verified",
                    model=model,
                    response=parsed,
                    attempts=attempt,
                    request_ids=tuple(request_ids),
                    payload=payload,
                )
            messages += [
                {"role": "assistant", "content": raw_text or "(empty response)"},
                {"role": "user", "content": _retry_message(problems)},
            ]
        return ClaudeAnalysis(
            status="rejected",
            model=model,
            issues=tuple(problems),
            attempts=2,
            request_ids=tuple(request_ids),
            payload=payload,
        )

    def _call(self, model: str, messages: list[dict[str, Any]]) -> tuple[str, str | None, str]:
        """One API call. Returns (text, request_id, stop_reason)."""
        try:
            response = self._get_client().messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                messages=messages,
                output_config={"format": {"type": "json_schema", "schema": output_schema()}},
            )
        except anthropic.AuthenticationError:
            raise _UnavailableError(
                "authentication failed: check ANTHROPIC_API_KEY or run `ant auth login`"
            ) from None
        except anthropic.PermissionDeniedError:
            raise _UnavailableError("the credentials lack permission for this model") from None
        except anthropic.NotFoundError:
            raise _UnavailableError("model not found: check ANTHROPIC_MODEL") from None
        except anthropic.RateLimitError:
            raise _UnavailableError("rate limited after retries; try again later") from None
        except anthropic.BadRequestError as exc:
            raise _UnavailableError(f"request rejected by the API ({exc.status_code})") from None
        except anthropic.APIStatusError as exc:
            raise _UnavailableError(f"API error ({exc.status_code}); try again later") from None
        except anthropic.APITimeoutError:
            raise _UnavailableError("the request timed out after retries") from None
        except anthropic.APIConnectionError:
            raise _UnavailableError("network error: could not reach the Anthropic API") from None
        except anthropic.AnthropicError as exc:  # e.g. no credentials configured at all
            raise _UnavailableError(f"Claude client error: {type(exc).__name__}") from None
        text = "".join(
            getattr(block, "text", "")
            for block in getattr(response, "content", [])
            if getattr(block, "type", None) == "text"
        )
        request_id = getattr(response, "_request_id", None)
        stop_reason = str(getattr(response, "stop_reason", "") or "")
        return text, request_id, stop_reason


class _UnavailableError(Exception):
    """Internal: the API could not be used. Messages never contain secrets."""
