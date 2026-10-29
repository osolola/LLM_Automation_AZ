"""Work out which MODULE_CLASS in an export is the one to document."""

from __future__ import annotations

from pathlib import Path

from src.ingest.decode import read_fhx
from src.ingest.splitter import children, split_top_level


def detect_main_class(path: Path) -> tuple[str | None, list[str]]:
    """Return ``(name, candidates)``.

    The main class is the ``MODULE_CLASS`` that no other class embeds as a ``MODULE_BLOCK``. ``name`` is ``None`` when
    that does not single out exactly one class; ``candidates`` lists what was left.
    """
    text, _ = read_fhx(path)
    classes = [b for b in split_top_level(text) if b.keyword == "MODULE_CLASS"]
    embedded = {c.attrs.get("MODULE", "") for b in classes for c in children(b, text) if c.keyword == "MODULE_BLOCK"}
    candidates = [b.name for b in classes if b.name not in embedded]
    return (candidates[0] if len(candidates) == 1 else None), candidates
