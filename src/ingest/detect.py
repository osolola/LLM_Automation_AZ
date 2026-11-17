"""Work out what an FHX export contains and which class in it to document."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from src.ingest.decode import read_fhx
from src.ingest.splitter import children, split_top_level

PHASE_KEYWORD = "BATCH_EQUIPMENT_PHASE_CLASS"


@dataclass(frozen=True)
class Detection:
    """``kind`` is ``"em"``, ``"phase"`` or ``None`` (not supported). ``reason`` says why in plain words."""

    kind: str | None
    name: str | None
    candidates: list[str] = field(default_factory=list)
    reason: str = ""


def detect(path: Path) -> Detection:
    """Classify an export.

    * One ``BATCH_EQUIPMENT_PHASE_CLASS`` is a phase class.
    * Otherwise the ``MODULE_CLASS`` that no other class embeds as a ``MODULE_BLOCK`` is the main class; it is an
      equipment module when it has ``COMMAND_nnnnn`` blocks, embeds modules, or its category says so. A class with none
      of those is a control module class, which this pipeline does not document.
    """
    text, _ = read_fhx(path)
    top = split_top_level(text)
    phases = [b.name for b in top if b.keyword == PHASE_KEYWORD]
    if len(phases) == 1:
        return Detection("phase", phases[0], phases, "phase class")
    if len(phases) > 1:
        return Detection(None, None, phases, f"the file holds {len(phases)} phase classes; say which one to document")
    classes = [b for b in top if b.keyword == "MODULE_CLASS"]
    embedded = {c.attrs.get("MODULE", "") for b in classes for c in children(b, text) if c.keyword == "MODULE_BLOCK"}
    candidates = [b for b in classes if b.name not in embedded]
    names = [b.name for b in candidates]
    if not candidates:
        kinds = sorted({b.keyword for b in top})
        return Detection(None, None, [], "no equipment module class or phase class in this file (it holds: " + ", ".join(kinds) + ")")
    if len(candidates) > 1:
        return Detection(None, None, names, f"{len(candidates)} classes could be the main one; say which to document")
    b = candidates[0]
    kids = children(b, text)
    is_em = (any(k.keyword == "FUNCTION_BLOCK" and re.fullmatch(r"COMMAND_\d+", k.name) for k in kids)
             or any(k.keyword == "MODULE_BLOCK" for k in kids) or "Equipment Module" in b.attrs.get("CATEGORY", ""))
    if is_em:
        return Detection("em", b.name, names, "equipment module class")
    return Detection(None, b.name, names, f"{b.name} is a control module class (no commands or embedded modules); only equipment module "
                                          "and phase classes can be documented")


def detect_main_class(path: Path) -> tuple[str | None, list[str]]:
    """``(name, candidates)``; ``name`` is ``None`` when the file has no single supported class."""
    d = detect(path)
    return (d.name if d.kind else None), d.candidates
