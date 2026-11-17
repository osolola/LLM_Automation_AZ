"""List everything in an FHX export and say what this pipeline can document, without chunking or calling a model."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from src.ingest.decode import read_fhx
from src.ingest.detect import detect
from src.ingest.splitter import children, read_props, split_top_level

_LIBRARY = {"FUNCTION_BLOCK_DEFINITION": "composite (function block definition)", "FUNCTION_BLOCK_TEMPLATE": "function block template",
            "MODULE_CLASS": "module class", "BATCH_EQUIPMENT_PHASE_CLASS": "phase class"}
_ROLES = {"ENUMERATION_SET": "enumeration", "ELECTRONIC_SIGNATURE_POLICY": "policy", "SCHEMA": "meta", "LOCALE": "meta"}


@dataclass
class BlockInfo:
    keyword: str
    name: str
    category: str
    description: str
    start_line: int
    end_line: int
    parameters: int                 # direct ATTRIBUTE children (the parameters the block declares)
    child_counts: dict[str, int]
    role: str                       # target | library | enumeration | policy | meta | other
    note: str = ""


@dataclass
class Inspection:
    source: str
    encoding: str
    line_count: int
    kind: str | None                # em | phase | None
    target: str | None
    reason: str
    blocks: list[BlockInfo] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def verdict(self) -> str:
        return f"{self.kind} {self.target}" if self.kind else f"unsupported: {self.reason}"


def inspect_fhx(path: Path) -> Inspection:
    """Read ``path`` and describe every top-level block. Never raises for a readable file, only reports."""
    text, info = read_fhx(path)
    det = detect(path)
    blocks: list[BlockInfo] = []
    for b in split_top_level(text):
        kids = children(b, text)
        counts = dict(sorted(Counter(k.keyword for k in kids).items()))
        props = read_props(b, text)
        is_target = det.kind is not None and b.name == det.name and b.keyword in ("MODULE_CLASS", "BATCH_EQUIPMENT_PHASE_CLASS")
        role = "target" if is_target else ("library" if b.keyword in _LIBRARY else _ROLES.get(b.keyword, "other"))
        note = {"target": f"documented as {'a phase class' if det.kind == 'phase' else 'an equipment module class'}"}.get(role, "")
        if not note and b.keyword == "MODULE_CLASS":
            note = "control module class (listed, not documented)"
        elif not note and role == "library":
            note = _LIBRARY[b.keyword]
        elif role == "other":
            note = "not recognised; ignored"
        blocks.append(BlockInfo(b.keyword, b.name, b.attrs.get("CATEGORY", ""), props.get("DESCRIPTION", ""), b.start_line, b.end_line,
                                counts.get("ATTRIBUTE", 0), counts, role, note))
    return Inspection(path.name, info.encoding, text.count("\n") + 1, det.kind, det.name if det.kind else None, det.reason, blocks)
