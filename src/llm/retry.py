"""Validation retries: feed the parse/validation error back to the model, at most 3 attempts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from src.llm.client import LLMClient, LLMResponse

M = TypeVar("M", bound=BaseModel)


@dataclass
class Attempt:
    response: LLMResponse
    error: str


class ExtractionFailed(RuntimeError):
    """Every attempt failed to parse or validate. Carries all attempts for the audit trail."""

    def __init__(self, stage: str, attempts: list[Attempt]) -> None:
        self.stage, self.attempts = stage, attempts
        last = attempts[-1].error.splitlines()[0][:200] if attempts else "no attempts"
        super().__init__(f"{stage}: {len(attempts)} attempts failed; last error: {last}")


def complete_validated(
    client: LLMClient,
    prompt: str,
    *,
    model: str,
    schema: type[M],
    system: str | None = None,
    stage: str = "",
    max_attempts: int = 3,
    reasoning_effort: str | None = None,
) -> tuple[M, LLMResponse, int]:
    """Call the model until its output validates against ``schema``.

    Returns:
        ``(validated_object, final_response, attempts_used)``.

    Raises:
        ExtractionFailed: After ``max_attempts`` invalid responses.
    """
    attempts: list[Attempt] = []
    current = prompt
    for n in range(1, max_attempts + 1):
        resp = client.complete(current, model=model, schema=schema, system=system, stage=stage, attempt=n, reasoning_effort=reasoning_effort)
        try:
            if resp.parsed is None:
                raise ValueError("response was not valid JSON")
            return schema.model_validate(resp.parsed), resp, n
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            err = str(exc)[:1500]
            attempts.append(Attempt(resp, err))
            current = (
                f"{prompt}\n\n# Your previous response was invalid\n{resp.text[:3000]}\n\n"
                f"# Validation error\n{err}\n\nReturn corrected JSON only."
            )
    raise ExtractionFailed(stage, attempts)
