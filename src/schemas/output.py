"""SpecDraft: what generation and review produce and the web team consumes."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import field_validator

from src.schemas.source import Provenance, Strict

# Review flags are questions for an engineer, never findings (CLAUDE.md rule 4).
_FORBIDDEN = re.compile(r"\b(bug|bugs|error|errors|incorrect|wrong|misconfigured|misconfiguration)\b", re.IGNORECASE)

FlagCategory = Literal[
    "contradiction", "omission", "internal", "question",
    "duplicate_actions", "unused_slots", "empty_display", "unreferenced_command",
]


class Sentence(Strict):
    """One sentence of generated prose. ``text`` carries no tag; tags are rendered from ``provenance``."""

    text: str
    provenance: list[Provenance]
    paragraph: int = 0  # sentences with the same number form one paragraph

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("sentence text must not be empty")
        return v

    @field_validator("provenance")
    @classmethod
    def _prov(cls, v: list[Provenance]) -> list[Provenance]:
        if not v:
            raise ValueError("every sentence needs at least one provenance entry")
        return v


class Section(Strict):
    heading: str
    number: str  # e.g. "6.1.5"
    sentences: list[Sentence]
    needs_review: bool = False


class ReviewFlag(Strict):
    id: str
    severity: Literal["question", "discrepancy", "omission"]
    category: FlagCategory = "question"
    source: Literal["code", "model"] = "model"
    summary: str
    detail: str
    provenance: list[Provenance]
    question: str

    @field_validator("summary")
    @classmethod
    def _summary_is_a_question_not_a_finding(cls, v: str) -> str:
        m = _FORBIDDEN.search(v)
        if m:
            raise ValueError(f"flag summary must not assert a defect (found {m.group(0)!r}); phrase it as a question")
        return v


class SpecDraft(Strict):
    module_name: str
    generated_at: str
    model_versions: dict[str, str]
    sections: list[Section]
    flags: list[ReviewFlag]
    status: Literal["DRAFT - for engineer review"] = "DRAFT - for engineer review"
