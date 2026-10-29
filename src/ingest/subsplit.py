"""Split the target MODULE_CLASS into one chunk per direct child block."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.ingest.classify import ChunkSet
from src.ingest.splitter import RawBlock, children

Part = tuple[str, "int | None"]  # (text, source start line or None for synthetic text)


@dataclass
class SubChunk:
    """A labeled piece of the target class.

    ``id`` is the first segment of any provenance ``block_path`` that points into this chunk.
    ``line_sources[i]`` is the 1-based source line of chunk line ``i`` (``None`` for synthetic lines).
    """

    id: str
    keyword: str
    text: str
    line_sources: list[int | None] = field(default_factory=list)
    resolves: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)

    @classmethod
    def from_parts(cls, id: str, keyword: str, parts: list[Part], resolves=(), aliases=()) -> SubChunk:
        texts: list[str] = []
        sources: list[int | None] = []
        for text, start in parts:
            texts.append(text)
            n = text.count("\n") + 1
            sources.extend((start + i) if start is not None else None for i in range(n))
        return cls(id, keyword, "\n".join(texts), sources, list(resolves), list(aliases))


def block_line_sources(block: RawBlock) -> list[int]:
    """Source line of every line of ``block.raw``."""
    return list(range(block.start_line, block.start_line + block.raw.count("\n") + 1))


def _remove_ranges(text: str, base: int, ranges: list[tuple[int, int]]) -> str:
    out, pos = [], 0
    for s, e in sorted(ranges):
        out.append(text[pos : s - base])
        pos = e - base
    out.append(text[pos:])
    return "".join(out)


def subsplit(cs: ChunkSet) -> list[SubChunk]:
    """Emit sub-chunks for ``cs.target``.

    * ``HEADER``: the class header line plus its direct ``KEY=value`` properties.
    * One chunk per ``FUNCTION_BLOCK`` / ``MODULE_BLOCK`` child, with the top-level
      ``FUNCTION_BLOCK_DEFINITION`` it points at appended (that is where SFC steps and
      ``FAIL_EXPRESSION`` actually live).
    * ``FAIL_EXPRESSION``: the nested ``ATTRIBUTE_INSTANCE`` holding the fail logic.
    * ``ATTRIBUTE_LIST``: every ``ATTRIBUTE`` and ``ATTRIBUTE_INSTANCE`` combined.
    * ``ALARMS`` and ``HISTORY``: the ``ATTRIBUTE_INSTANCE`` blocks that carry alarm values or
      history data points (exact subsets of ``ATTRIBUTE_LIST``, for small focused prompts).
    """
    t, tgt = cs.text, cs.target
    kids = children(tgt, t)
    out: list[SubChunk] = []

    props = _remove_ranges(t[tgt.body_start : tgt.body_end], tgt.body_start, [(k.start, k.end) for k in kids])
    props = "\n".join(line for line in props.split("\n") if line.strip())
    header_text = t[tgt.start : tgt.body_start]
    out.append(SubChunk.from_parts("HEADER", "HEADER",
                                   [(header_text, tgt.start_line), (props, None), ("}", None)]))

    for k in kids:
        if k.keyword not in ("FUNCTION_BLOCK", "MODULE_BLOCK"):
            continue
        parts: list[Part] = [(k.raw, k.start_line)]
        resolves: list[str] = []
        d = cs.index.get(k.attrs.get("DEFINITION", ""))
        if d is not None and d.keyword == "FUNCTION_BLOCK_DEFINITION":
            parts += [("", None), (f"/* RESOLVED DEFINITION {d.name} (source lines {d.start_line}-{d.end_line}) */", None),
                      (d.raw, d.start_line)]
            resolves.append(d.name)
        out.append(SubChunk.from_parts(k.name, k.keyword, parts, resolves))

    for k in kids:
        d = cs.index.get(k.attrs.get("DEFINITION", ""))
        if d is None or d.keyword != "FUNCTION_BLOCK_DEFINITION":
            continue
        for g in children(d, t):
            if g.keyword == "ATTRIBUTE_INSTANCE" and g.name == "FAIL_EXPRESSION/T_EXPRESSION":
                out.append(SubChunk.from_parts("FAIL_EXPRESSION", "ATTRIBUTE_INSTANCE", [(g.raw, g.start_line)], [d.name],
                                               [f"{tgt.keyword}/FAIL_EXPRESSION", f"{k.name}/FAIL_EXPRESSION"]))

    # Just the monitor slot declarations and hold-monitor descriptions (a ~1.5k-token subset of MONITOR, for a small prompt).
    mon = next((k for k in kids if k.name == "MONITOR"), None)
    md = cs.index.get(mon.attrs.get("DEFINITION", "")) if mon else None
    if md is not None:
        picks = [g for g in children(md, t)
                 if (g.keyword == "ATTRIBUTE" and re.fullmatch(r"[HS]M_\d\d", g.name))
                 or (g.keyword == "ATTRIBUTE_INSTANCE" and re.fullmatch(r"HM\d\d/DESC", g.name))]
        if picks:
            out.append(SubChunk.from_parts("MONITOR_SLOTS", "MONITOR_SLOTS", [(g.raw, g.start_line) for g in picks], [md.name]))

    attrs = [k for k in kids if k.keyword in ("ATTRIBUTE", "ATTRIBUTE_INSTANCE")]
    alarms = [a for a in attrs if a.keyword == "ATTRIBUTE_INSTANCE" and "PRIORITY_NAME=" in a.raw]
    hist = [a for a in attrs if a.keyword == "ATTRIBUTE_INSTANCE" and "HISTORY_DATA_POINT" in a.raw]
    for cid, group in (("ATTRIBUTE_LIST", attrs), ("ALARMS", alarms), ("HISTORY", hist)):
        out.append(SubChunk.from_parts(cid, cid, [(a.raw, a.start_line) for a in group]))
    return out
