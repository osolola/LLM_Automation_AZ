"""Code checks on what generated prose says about the logic (no model involved)."""

from __future__ import annotations

import re

from src.schemas import EquipmentModule, Section

FIRST_MATCH = re.compile(
    r"first (?:matching|match|condition)|stops? (?:at|after|once|evaluat)|only the first|no (?:later|further|other) "
    r"(?:check|condition)|not (?:reached|evaluated)|only reached when|only evaluated", re.IGNORECASE)


def first_match_stated(text: str) -> bool:
    return FIRST_MATCH.search(text) is not None


def fail_labels(module: EquipmentModule) -> list[str]:
    """Distinct failure values in branch order, e.g. ``Device Failure``, without the set prefix."""
    out: list[str] = []
    for b in module.fail_logic:
        label = b.fail_value.strip("'").split(":")[-1]
        if label not in out:
            out.append(label)
    return out


def labels_in_order(text: str, module: EquipmentModule) -> bool:
    pos = [text.find(label) for label in fail_labels(module)]
    return all(p >= 0 for p in pos) and pos == sorted(pos)


def branch_sequence(section: Section) -> list[int]:
    """BRANCH_n numbers in the order each is first cited (an overview sentence may cite all of them up front)."""
    seq: list[int] = []
    for s in section.sentences:
        for p in s.provenance:
            m = re.search(r"/BRANCH_(\d+)$", p.block_path)
            if m and int(m.group(1)) not in seq:
                seq.append(int(m.group(1)))
    return seq
