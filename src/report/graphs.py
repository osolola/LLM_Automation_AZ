"""Step-to-step structure of each command (its SFC graph), read from the export by code. Used to draw the flow charts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.ingest.sfc import read_sfc
from src.ingest.store import ChunkStore
from src.review.deterministic import is_message_only
from src.schemas import EquipmentModule


@dataclass(frozen=True)
class StepNode:
    name: str
    description: str
    initial: bool
    actions: int
    message_only: int


@dataclass(frozen=True)
class Edge:
    source: str
    transition: str
    target: str | None      # None = the command ends
    description: str
    expression: str


@dataclass
class SfcGraph:
    command: str            # the block name (COMMAND_00001 / RUN_LOGIC); also the label
    value: int | None
    steps: list[StepNode] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)


def sfc_graph(store: ChunkStore, label: str, value: int | None, steps, transitions) -> SfcGraph:
    """One graph. Names, descriptions and counts come from the verified steps; connections from the source SFC."""
    g = SfcGraph(label, value, [
        StepNode(s.name, s.description, s.is_initial, len(s.actions), sum(1 for a in s.actions if is_message_only(a.expression)))
        for s in steps])
    entry = store.resolve(label)
    src = read_sfc(store, entry) if entry is not None else None
    if src is not None:
        tr = {t.name: t for t in transitions}
        for step, trans in src.s2t:
            t = tr.get(trans)
            for target in src.t2s.get(trans) or [None]:
                g.edges.append(Edge(step, trans, target, t.description if t else "",
                                    re.sub(r"\s+", " ", t.expression).strip() if t else ""))
    return g


def command_graphs(store: ChunkStore, module: EquipmentModule) -> dict[str, SfcGraph]:
    """One graph per EM command block."""
    return {c.block: sfc_graph(store, c.block, c.enum_value, c.steps, c.transitions) for c in module.commands}


def logic_graphs(store: ChunkStore, logics) -> dict[str, SfcGraph]:
    """One graph per phase logic (RUN_LOGIC, HOLD_LOGIC, ...)."""
    return {x.name: sfc_graph(store, x.name, None, x.steps, x.transitions) for x in logics}
