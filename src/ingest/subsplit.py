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
    """Sub-chunks for the target class, whichever kind it is."""
    return _subsplit_phase(cs) if cs.kind == "phase" else _subsplit_em(cs)


def _subsplit_em(cs: ChunkSet) -> list[SubChunk]:
    """Emit sub-chunks for an equipment module class ``cs.target``.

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

    # All embedded modules together, so reading them is one call however many there are.
    mods = [k for k in kids if k.keyword == "MODULE_BLOCK"]
    if mods:
        out.append(SubChunk.from_parts("MODULE_BLOCKS", "MODULE_BLOCKS", [(k.raw, k.start_line) for k in mods]))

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


_PHASE_LOGICS = ("RUN_LOGIC", "HOLD_LOGIC", "STOP_LOGIC", "ABORT_LOGIC", "RESTART_LOGIC")


def _line_of(block: RawBlock, needle_re: str) -> tuple[str, int] | None:
    """The first line of ``block.raw`` matching ``needle_re`` and its source line number."""
    for i, line in enumerate(block.raw.split("\n")):
        if re.match(needle_re, line.strip()):
            return line, block.start_line + i
    return None


def _subsplit_phase(cs: ChunkSet) -> list[SubChunk]:
    """Emit sub-chunks for a ``BATCH_EQUIPMENT_PHASE_CLASS`` target.

    A phase keeps its content one level deeper than an equipment module: ``BATCH_PHASE_DEFINITION`` (parameters) and
    ``PHASE_CLASS_ALGORITHM`` (the logic function blocks and every attribute). Chunks:

    * ``HEADER``: the class header, its direct properties and the signature policy line from the definition.
    * ``PHASE_PARAMETERS``: every ``BATCH_PHASE_PARAMETER`` and ``BATCH_MESSAGE``.
    * One chunk per logic ``FUNCTION_BLOCK`` (``RUN_LOGIC`` ... ``FAIL_MONITOR``), with the definition it points at.
    * ``FAIL_EXPRESSION``, ``HOLD_CONDITIONS`` (hold monitor conditions and their descriptions) and ``SENTINELS``
      (the sentinel monitor links), all read from the fail-monitor composite or its overrides.
    * ``ATTRIBUTE_LIST``, and ``ALARMS`` / ``HISTORY`` only if the phase has any.
    """
    t, tgt = cs.text, cs.target
    kids = children(tgt, t)
    bpd = next((k for k in kids if k.keyword == "BATCH_PHASE_DEFINITION"), None)
    pca = next((k for k in kids if k.keyword == "PHASE_CLASS_ALGORITHM"), None)
    out: list[SubChunk] = []

    props = _remove_ranges(t[tgt.body_start : tgt.body_end], tgt.body_start, [(k.start, k.end) for k in kids])
    props = "\n".join(line for line in props.split("\n") if line.strip())
    parts: list[Part] = [(t[tgt.start : tgt.body_start], tgt.start_line), (props, None)]
    sig = _line_of(bpd, r"ELECTRONIC_SIGNATURE_POLICY\s*=") if bpd else None
    if sig:
        parts.append((sig[0].strip(), sig[1]))
    out.append(SubChunk.from_parts("HEADER", "HEADER", parts + [("}", None)]))

    bkids = children(bpd, t) if bpd else []
    params = [k for k in bkids if k.keyword in ("BATCH_PHASE_PARAMETER", "BATCH_MESSAGE")]
    out.append(SubChunk.from_parts("PHASE_PARAMETERS", "PHASE_PARAMETERS", [(k.raw, k.start_line) for k in params]))

    pkids = children(pca, t) if pca else []
    for k in pkids:
        if k.keyword != "FUNCTION_BLOCK":
            continue
        fparts: list[Part] = [(k.raw, k.start_line)]
        resolves: list[str] = []
        d = cs.index.get(k.attrs.get("DEFINITION", ""))
        if d is not None and d.keyword == "FUNCTION_BLOCK_DEFINITION":
            fparts += [("", None), (f"/* RESOLVED DEFINITION {d.name} (source lines {d.start_line}-{d.end_line}) */", None), (d.raw, d.start_line)]
            resolves.append(d.name)
        out.append(SubChunk.from_parts(k.name, k.keyword, fparts, resolves))

    fm = next((k for k in pkids if k.keyword == "FUNCTION_BLOCK" and k.name == "FAIL_MONITOR"), None)
    fd = cs.index.get(fm.attrs.get("DEFINITION", "")) if fm else None
    if fd is not None:
        gk = children(fd, t)
        for g in gk:
            if g.keyword == "ATTRIBUTE_INSTANCE" and g.name == "FAIL_EXPRESSION/T_EXPRESSION":
                out.append(SubChunk.from_parts("FAIL_EXPRESSION", "ATTRIBUTE_INSTANCE", [(g.raw, g.start_line)], [fd.name],
                                               [f"{tgt.keyword}/FAIL_EXPRESSION", "FAIL_MONITOR/FAIL_EXPRESSION"]))
        holds = [g for g in gk if g.keyword == "ATTRIBUTE_INSTANCE" and (g.name == "CND_DESC/T_EXPRESSION" or re.fullmatch(r"HM\d\d/T_EXPRESSION", g.name))]
        out.append(SubChunk.from_parts("HOLD_CONDITIONS", "HOLD_CONDITIONS", [(g.raw, g.start_line) for g in holds], [fd.name]))
    sentinels = [k for k in pkids if k.keyword == "ATTRIBUTE_INSTANCE" and k.name.startswith("FAIL_MONITOR/SENTINEL_ENG/")]
    out.append(SubChunk.from_parts("SENTINELS", "SENTINELS", [(k.raw, k.start_line) for k in sentinels]))

    attrs = [k for k in pkids if k.keyword in ("ATTRIBUTE", "ATTRIBUTE_INSTANCE")]
    alarms = [a for a in attrs if a.keyword == "ATTRIBUTE_INSTANCE" and "PRIORITY_NAME=" in a.raw]
    hist = [a for a in attrs if a.keyword == "ATTRIBUTE_INSTANCE" and "HISTORY_DATA_POINT" in a.raw]
    for cid, group in (("ATTRIBUTE_LIST", attrs), ("ALARMS", alarms), ("HISTORY", hist)):
        if group:
            out.append(SubChunk.from_parts(cid, cid, [(a.raw, a.start_line) for a in group]))
    return out
