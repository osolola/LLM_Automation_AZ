"""Numbers instead of opinions. Every function is pure code over the verifiers; no model judges a model."""

from __future__ import annotations

from src.schemas import EquipmentModule, Section, SpecDraft
from src.verify.prose import verify_prose
from src.verify.provenance import iter_provenance
from src.verify.report import VerifyReport
from src.verify.semantic import first_match_stated


def section_score(report: VerifyReport, *prefixes: str) -> tuple[int, int]:
    """``(passed, total)`` over the checks whose field path starts with any prefix."""
    hits = [ok for path, ok in report.log if path.startswith(prefixes)]
    return sum(hits), len(hits)


def extraction_accuracy(report: VerifyReport, *prefixes: str) -> float:
    """Fields correct / fields in the answer key."""
    ok, total = section_score(report, *prefixes)
    return ok / total if total else 0.0


def coverage(found: dict[str, int], expected: dict[str, int]) -> dict[str, float]:
    """Items found / expected per kind (commands, alarms, monitors, fail branches), capped at 1.0."""
    return {k: min(found.get(k, 0), v) / v for k, v in expected.items() if v}


def fail_order_score(module_or_branches, key: dict) -> float:
    """1.0 only if every key branch is present, in the key's order, with the right fail value; else 0.0."""
    branches = getattr(module_or_branches, "fail_logic", module_or_branches)
    ordered = sorted(branches, key=lambda b: b.order)
    want = key["fail_branches"]
    if len(ordered) != len(want):
        return 0.0
    import re
    norm = lambda s: re.sub(r"\s+", " ", s).strip()
    for b, k in zip(ordered, want):
        if norm(k["condition_contains"]) not in norm(b.condition) or norm(b.fail_value) != norm(k["fail_value"]):
            return 0.0
        if "reached_via_contains" in k and not any(norm(k["reached_via_contains"]) in norm(v) for v in b.reached_via):
            return 0.0
    return 1.0


def hallucination_count(section: Section, module: EquipmentModule) -> int:
    """Tags, paths and numbers in the prose that are not in the extracted module."""
    return sum(1 for f in verify_prose(section, module).failures if f.kind in ("prose_token", "prose_number"))


def provenance_rate(section: Section, module: EquipmentModule) -> float:
    """Sentences with a valid tag / total sentences."""
    if not section.sentences:
        return 0.0
    known = {p.block_path for _, p in iter_provenance(module)}
    ok = sum(1 for s in section.sentences if s.provenance and all(
        any(p.block_path == k or k.startswith(p.block_path + "/") or p.block_path.startswith(k + "/") for k in known) for p in s.provenance))
    return ok / len(section.sentences)


def planted_error_recall(caught: list[bool]) -> float:
    return sum(caught) / len(caught) if caught else 0.0


__all__ = [
    "SpecDraft",
    "coverage",
    "extraction_accuracy",
    "fail_order_score",
    "first_match_stated",
    "hallucination_count",
    "planted_error_recall",
    "provenance_rate",
    "section_score",
]
