"""Run the chunker: decode, split, classify, strip, sub-split and write ``data/chunks``."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from src.ingest.classify import ChunkSet, classify
from src.ingest.decode import DecodeInfo, read_fhx
from src.ingest.splitter import RawBlock, split_top_level
from src.ingest.strip import strip_noise
from src.ingest.subsplit import SubChunk, block_line_sources, subsplit


@dataclass
class ChunkRun:
    """Result of :func:`run_chunker`."""

    chunkset: ChunkSet
    decode: DecodeInfo
    subchunks: list[SubChunk]
    index: list[dict]
    target_chars_before: int
    target_chars_after: int
    total_blocks: int
    out_dir: Path | None = None


def _safe(name: str) -> str:
    return re.sub(r"[^\w.\-]", "_", name)


def run_chunker(input_path: Path, class_name: str, out_dir: Path) -> ChunkRun:
    """Chunk ``input_path`` into ``out_dir`` and write ``index.json``.

    Returns:
        A :class:`ChunkRun` with the in-memory results and summary numbers.
    """
    text, info = read_fhx(input_path)
    blocks = split_top_level(text)
    cs = classify(blocks, text, class_name)
    subs = subsplit(cs)

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.fhx"):
        old.unlink()

    index: list[dict] = []
    used: set[str] = set()

    def emit(chunk_id: str, keyword: str, role: str, raw: str, line_sources: list, resolves=(), aliases=()) -> None:
        stripped, _, kept = strip_noise(raw)
        fname = f"{keyword}__{_safe(chunk_id)}.fhx" if chunk_id else f"{keyword}.fhx"
        while fname in used:
            fname = fname.replace(".fhx", "_dup.fhx")
        used.add(fname)
        (out_dir / fname).write_text(stripped, encoding="utf-8", newline="\n")
        lines = [line_sources[i] for i in kept]  # source line of each surviving chunk line
        real = [x for x in lines if x is not None]
        if not real:      # an empty group (a phase has no alarms or history): no chunk rather than a chunk of nothing
            return
        index.append(
            {
                "name": chunk_id,
                "keyword": keyword,
                "role": role,
                "char_count": len(stripped),
                "char_count_unstripped": len(raw),
                "est_tokens": len(stripped) // 4,
                "file": fname,
                "start_line": min(real),
                "end_line": max(real),
                "lines": lines,
                "resolves": list(resolves),
                "aliases": list(aliases),
            }
        )

    def emit_block(b: RawBlock, role: str) -> None:
        emit(b.name, b.keyword, role, b.raw, block_line_sources(b))

    emit_block(cs.target, "target")
    for b in cs.library:
        emit_block(b, "library")
    for b in cs.enumerations.values():
        emit_block(b, "enumeration")
    for b in cs.policies:
        emit_block(b, "policy")
    for b in cs.meta:
        emit_block(b, "meta")
    for s_ in subs:
        emit(s_.id, s_.keyword, "sub", s_.text, s_.line_sources, s_.resolves, s_.aliases)

    payload = {
        "source": input_path.name,
        "class": class_name,
        "kind": cs.kind,
        "encoding": info.encoding,
        "original_line_ending": info.original_line_ending,
        "chunks": index,
    }
    (out_dir / "index.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    target_entry = next(e for e in index if e["role"] == "target")
    return ChunkRun(cs, info, subs, index, target_entry["char_count_unstripped"], target_entry["char_count"], len(blocks), out_dir)
