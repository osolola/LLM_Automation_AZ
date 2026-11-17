"""Stage 4: a different model family checks the draft against the extracted JSON."""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from typing import Literal

from pydantic import field_validator

from src.config import Settings
from src.llm.client import LLMClient
from src.llm.retry import ExtractionFailed, complete_validated
from src.review.deterministic import draft_flags, module_flags
from src.schemas import EquipmentModule, Provenance, ReviewFlag, SpecDraft
from src.schemas.output import _FORBIDDEN
from src.schemas.source import Strict

PROMPT = Path(__file__).parent / "prompts" / "review.md"
_FAMILIES = [("gpt-oss", "openai-oss"), ("qwen", "qwen"), ("qwq", "qwen"), ("deepseek", "deepseek"), ("llama", "llama"),
             ("gemma", "gemma"), ("phi", "phi"), ("mistral", "mistral"), ("devstral", "mistral"), ("mixtral", "mistral")]


class ReviewerFamilyError(RuntimeError):
    """The reviewer and the generator are the same model family."""


def model_family(model: str) -> str:
    name = model.lower().split("/")[-1]
    return next((fam for prefix, fam in _FAMILIES if name.startswith(prefix)), name.split(":")[0])


def check_families(generate_model: str, review_model: str, *, allow_same: bool = False) -> None:
    """Assert the reviewer is a different family from the generator, and warn loudly if not."""
    if model_family(generate_model) == model_family(review_model):
        msg = (f"REVIEW MODEL {review_model!r} IS THE SAME FAMILY AS GENERATION MODEL {generate_model!r}: "
               "a model reviewing its own family's output repeats its blind spots.")
        warnings.warn(msg, stacklevel=2)
        if not allow_same:
            raise ReviewerFamilyError(msg)


class FlagOut(Strict):
    category: Literal["contradiction", "omission", "internal", "question"]
    summary: str
    detail: str
    question: str
    provenance: list[str]

    @field_validator("summary")
    @classmethod
    def _question_not_finding(cls, v: str) -> str:
        m = _FORBIDDEN.search(v)
        if m:
            raise ValueError(f"summary must not assert a defect (found {m.group(0)!r}); phrase the flag as a question")
        return v


class ReviewOut(Strict):
    flags: list[FlagOut]


_SEVERITY = {"contradiction": "discrepancy", "internal": "discrepancy", "omission": "omission", "question": "question"}


def llm_flags(draft: SpecDraft, module: EquipmentModule, client: LLMClient, model: str, already: list[str]) -> list[ReviewFlag]:
    """Ask ``model`` for review flags. An unusable reply becomes one explanatory flag, never an exception."""
    lines = [f"[{sec.number}#{i}] {s.text}  <- " + ", ".join(p.block_path for p in s.provenance)
             for sec in draft.sections for i, s in enumerate(sec.sentences)]
    prompt = (PROMPT.read_text(encoding="utf-8")
              .replace("<<ALREADY>>", "; ".join(already) or "nothing yet")
              .replace("<<DRAFT>>", "\n".join(lines))
              .replace("<<MODULE>>", module.model_dump_json(indent=1, exclude={"monitors"}))
              .replace("<<SCHEMA>>", json.dumps(ReviewOut.model_json_schema(), separators=(",", ":"))))
    try:
        out, _, _ = complete_validated(client, prompt, model=model, schema=ReviewOut, stage="review")
    except ExtractionFailed as exc:
        return [ReviewFlag(
            id="REV-UNAVAILABLE", severity="question", category="question", source="code",
            summary="The model-based review did not produce usable output",
            detail=str(exc)[:500], provenance=[Provenance(block_path="HEADER")],
            question="Please review this draft without the automated second pass, or re-run the review.")]
    return [ReviewFlag(
        id=f"REV-{i}", severity=_SEVERITY[f.category], category=f.category, source="model", summary=f.summary,
        detail=f.detail, provenance=[Provenance(block_path=p) for p in f.provenance] or [Provenance(block_path="HEADER")],
        question=f.question) for i, f in enumerate(out.flags, 1)]


def review_draft(draft: SpecDraft, module: EquipmentModule, client: LLMClient, settings: Settings, *,
                 allow_same_family: bool = False) -> SpecDraft:
    """Return ``draft`` with deterministic flags first, then model flags, merged without duplicate ids."""
    det = module_flags(module) + draft_flags(draft, module)
    model_flags: list[ReviewFlag] = []
    if settings.model_review_enabled and module.kind == "em":   # the second-model review is written for equipment modules only
        check_families(settings.model_generate, settings.model_review, allow_same=allow_same_family)
        model_flags = llm_flags(draft, module, client, settings.model_review, [f.summary for f in det])
    merged: dict[str, ReviewFlag] = {}
    for f in [*det, *draft.flags, *model_flags]:
        merged.setdefault(f.id, f)
    versions = {**draft.model_versions, **({"review": settings.model_review} if model_flags or (settings.model_review_enabled and module.kind == "em") else {})}
    return draft.model_copy(update={"flags": list(merged.values()), "model_versions": versions})
