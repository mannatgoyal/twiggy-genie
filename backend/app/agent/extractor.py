"""Bounded intent extraction runner with single validation-repair retry."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from app.agent.extraction_schemas import (
    ExtractionResult,
    ExtractionValidationError,
    build_fallback_clarification,
    extraction_json_schema,
    parse_and_validate_extraction,
)
from app.agent.llm_provider import LLMProvider, LLMProviderError
from app.agent.prompts import build_extraction_messages, build_repair_messages


@dataclass(frozen=True)
class ExtractionOutcome:
    """Structured result of running extraction + validation + optional repair retry."""

    ok: bool
    result: ExtractionResult
    attempts: int
    repaired: bool
    latency_ms: float
    error_code: str | None = None
    error_message: str | None = None


async def extract_intent(
    provider: LLMProvider,
    user_message: str,
    *,
    compact_context: dict[str, Any] | None = None,
    max_tokens: int = 256,
    temperature: float = 0.0,
) -> ExtractionOutcome:
    """Run schema-constrained intent extraction with at most 1 repair retry.

    Always returns a valid `ExtractionResult` (falling back safely to a
    non-mutating `clarify` result if provider or validation fails).
    """
    started = time.perf_counter()
    schema = extraction_json_schema()

    if not user_message or not user_message.strip():
        return ExtractionOutcome(
            ok=False,
            result=build_fallback_clarification("Please tell me what you'd like to eat or do."),
            attempts=0,
            repaired=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error_code="EMPTY_USER_MESSAGE",
            error_message="User message was empty.",
        )

    messages = build_extraction_messages(user_message, compact_context=compact_context)
    try:
        raw_first = await provider.generate_json(
            messages,
            json_schema=schema,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except LLMProviderError as exc:
        return ExtractionOutcome(
            ok=False,
            result=build_fallback_clarification(
                "I'm having trouble understanding your request right now. Please try again."
            ),
            attempts=1,
            repaired=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error_code=exc.code,
            error_message=exc.message,
        )

    try:
        validated = parse_and_validate_extraction(raw_first)
        return ExtractionOutcome(
            ok=True,
            result=validated,
            attempts=1,
            repaired=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )
    except ExtractionValidationError as first_err:
        repair_messages = build_repair_messages(user_message, raw_first, str(first_err))

    # Single bounded repair retry
    try:
        raw_second = await provider.generate_json(
            repair_messages,
            json_schema=schema,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except LLMProviderError as exc:
        return ExtractionOutcome(
            ok=False,
            result=build_fallback_clarification(
                "I'm having trouble understanding your request right now. Please try again."
            ),
            attempts=2,
            repaired=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error_code=exc.code,
            error_message=exc.message,
        )

    try:
        repaired = parse_and_validate_extraction(raw_second)
        return ExtractionOutcome(
            ok=True,
            result=repaired,
            attempts=2,
            repaired=True,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )
    except ExtractionValidationError as second_err:
        return ExtractionOutcome(
            ok=False,
            result=build_fallback_clarification(
                "Sorry, I couldn't parse that clearly. Could you rephrase what dish, cuisine, or action you want?"
            ),
            attempts=2,
            repaired=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error_code="LLM_EXTRACTION_INVALID",
            error_message=str(second_err),
        )
