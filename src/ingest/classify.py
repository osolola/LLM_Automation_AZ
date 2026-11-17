"""Sort top-level blocks into the target class, library definitions, enumerations and metadata."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from src.ingest.splitter import ChunkerError, RawBlock

logger = logging.getLogger(__name__)

_LIBRARY_KEYWORDS = {"MODULE_CLASS", "FUNCTION_BLOCK_DEFINITION", "FUNCTION_BLOCK_TEMPLATE", "BATCH_EQUIPMENT_PHASE_CLASS"}
_TARGET_KEYWORDS = ("MODULE_CLASS", "BATCH_EQUIPMENT_PHASE_CLASS")


@dataclass
class ChunkSet:
    """All top-level blocks of one FHX file, classified.

    ``text`` is the full decoded source, kept so child blocks can be re-split by offset.
    """

    text: str
    target: RawBlock
    library: list[RawBlock] = field(default_factory=list)
    enumerations: dict[str, RawBlock] = field(default_factory=dict)
    policies: list[RawBlock] = field(default_factory=list)
    meta: list[RawBlock] = field(default_factory=list)
    index: dict[str, RawBlock] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """``"phase"`` for a batch phase class, ``"em"`` for an equipment module class."""
        return "phase" if self.target.keyword == "BATCH_EQUIPMENT_PHASE_CLASS" else "em"

    def all_blocks(self) -> list[RawBlock]:
        blocks = [self.target, *self.library, *self.enumerations.values(), *self.policies, *self.meta]
        return sorted(blocks, key=lambda b: b.start)


def classify(blocks: list[RawBlock], text: str, class_name: str) -> ChunkSet:
    """Classify top-level ``blocks``.

    Args:
        blocks: Output of :func:`src.ingest.splitter.split_top_level`.
        text: The source text the blocks came from.
        class_name: ``NAME`` of the ``MODULE_CLASS`` or ``BATCH_EQUIPMENT_PHASE_CLASS`` to document.

    Raises:
        ChunkerError: If no class named ``class_name`` exists.
    """
    target = next((b for b in blocks if b.keyword in _TARGET_KEYWORDS and b.name == class_name), None)
    if target is None:
        classes = [b.name for b in blocks if b.keyword in _TARGET_KEYWORDS]
        raise ChunkerError(f"Class {class_name!r} not found. Classes in file: {classes}")
    cs = ChunkSet(text=text, target=target)
    for b in blocks:
        if b is target:
            pass
        elif b.keyword in _LIBRARY_KEYWORDS:
            cs.library.append(b)
        elif b.keyword == "ENUMERATION_SET":
            cs.enumerations[b.name] = b
        elif b.keyword == "ELECTRONIC_SIGNATURE_POLICY":
            cs.policies.append(b)
        elif b.keyword in ("SCHEMA", "LOCALE"):
            cs.meta.append(b)
        else:
            logger.warning("Unclassified top-level block %s %s (line %d); filed as library", b.keyword, b.name, b.start_line)
            cs.library.append(b)
        if b.name:
            if b.name in cs.index:
                logger.warning("Duplicate block name %r (%s line %d); keeping the first", b.name, b.keyword, b.start_line)
            else:
                cs.index[b.name] = b
    return cs
