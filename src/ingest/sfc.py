"""Read one Sequential Function Chart (SFC) from a chunk, by code.

EM commands and phase logics (RUN_LOGIC, HOLD_LOGIC, ...) are the same thing in the export: a ``FUNCTION_BLOCK`` whose
``FUNCTION_BLOCK_DEFINITION`` holds an ``SFC_ALGORITHM`` with ``STEP`` / ``ACTION`` / ``TRANSITION`` blocks and the
connections between them. The chunker appends the resolved definition to the function block's chunk, so one chunk holds
everything. This module is the single place that walks that structure; the code reader, the model planner and the flow
charts all use it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.ingest.splitter import RawBlock, children, read_props, split_blocks
from src.ingest.store import ChunkEntry, ChunkStore
from src.schemas import Action, Provenance, Step, Transition


@dataclass(frozen=True)
class SfcSource:
    entry: ChunkEntry
    text: str
    definition: RawBlock
    sfc: RawBlock
    initial_step: str
    steps: list[RawBlock]
    transitions: list[RawBlock]
    s2t: list[tuple[str, str]]                          # (step, transition) in source order
    t2s: dict[str, list[str]] = field(default_factory=dict)  # transition -> next steps
    enabled_raw: str = ""                               # the ENABLED attribute instance block, if any
    enabled_cv: str | None = None                       # its CV value (EM commands: T/F)


def prov(store: ChunkStore, path: str, needle: str | None = None, after: str | None = None) -> Provenance:
    """Provenance for ``path``, with source lines found by searching ``needle`` (after ``after``) in the chunk."""
    entry = store.resolve(path)
    assert entry is not None, f"path {path} resolves to no chunk"
    lines = store.locate(entry, needle, after) if needle else None
    return Provenance(block_path=path, chunk_file=entry.file,
                      start_line=lines[0] if lines else None, end_line=lines[1] if lines else None)


def value_props(inst: RawBlock, text: str) -> dict[str, str]:
    """Properties of the ``VALUE`` child of an ``ATTRIBUTE_INSTANCE``."""
    v = next((c for c in children(inst, text) if c.keyword == "VALUE"), None)
    return read_props(v, text) if v else {}


def read_sfc(store: ChunkStore, entry: ChunkEntry) -> SfcSource | None:
    """The SFC in ``entry``'s chunk, or ``None`` if the chunk's definition is not an SFC (e.g. an FBD composite)."""
    text = store.text(entry)
    d = next((b for b in split_blocks(text) if b.keyword == "FUNCTION_BLOCK_DEFINITION"), None)
    if d is None:
        return None
    kids = children(d, text)
    sfc = next((k for k in kids if k.keyword == "SFC_ALGORITHM"), None)
    if sfc is None:
        return None
    sk = children(sfc, text)
    t2s: dict[str, list[str]] = {}
    for k in sk:
        if k.keyword == "TRANSITION_STEP_CONNECTION":
            t2s.setdefault(k.attrs.get("TRANSITION", ""), []).append(k.attrs.get("STEP", ""))
    en = next((k for k in kids if k.keyword == "ATTRIBUTE_INSTANCE" and k.name == "ENABLED"), None)
    return SfcSource(
        entry=entry, text=text, definition=d, sfc=sfc, initial_step=read_props(sfc, text).get("INITIAL_STEP", ""),
        steps=[k for k in sk if k.keyword == "STEP"], transitions=[k for k in sk if k.keyword == "TRANSITION"],
        s2t=[(k.attrs.get("STEP", ""), k.attrs.get("TRANSITION", "")) for k in sk if k.keyword == "STEP_TRANSITION_CONNECTION"],
        t2s=t2s, enabled_raw=en.raw if en else "", enabled_cv=value_props(en, text).get("CV") if en else None)


def build_steps_and_transitions(store: ChunkStore, src: SfcSource, prefix: str) -> tuple[list[Step], list[Transition]]:
    """Steps (with their actions) and transitions, exactly as in the source. ``prefix`` starts every block path."""
    text = src.text
    steps: list[Step] = []
    for k in src.steps:
        actions = []
        for a in children(k, text):
            if a.keyword != "ACTION":
                continue
            ap = read_props(a, text)
            actions.append(Action(
                id=a.name, description=ap.get("DESCRIPTION", ""), qualifier=ap.get("QUALIFIER", ""),
                expression=ap.get("EXPRESSION", ""), confirm_expression=ap.get("CONFIRM_EXPRESSION") or None,
                delay_expression=ap.get("DELAY_EXPRESSION") or None,
                provenance=prov(store, f"{prefix}/{k.name}/{a.name}", f'ACTION NAME="{a.name}"', f'STEP NAME="{k.name}"')))
        steps.append(Step(name=k.name, description=read_props(k, text).get("DESCRIPTION", ""),
                          is_initial=k.name == src.initial_step, actions=actions,
                          provenance=prov(store, f"{prefix}/{k.name}", f'STEP NAME="{k.name}"')))
    transitions = []
    for k in src.transitions:
        tp = read_props(k, text)
        transitions.append(Transition(name=k.name, description=tp.get("DESCRIPTION", ""), expression=tp.get("EXPRESSION", ""),
                                      provenance=prov(store, f"{prefix}/{k.name}", f'TRANSITION NAME="{k.name}"')))
    return steps, transitions
