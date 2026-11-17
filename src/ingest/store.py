"""Read access to ``data/chunks``: resolve a provenance ``block_path`` to its chunk and source lines."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ChunkEntry:
    name: str
    keyword: str
    role: str
    file: str
    lines: list  # source line per chunk line (None for synthetic lines)
    start_line: int
    end_line: int
    aliases: tuple[str, ...]


class ChunkStore:
    """Loads ``index.json`` and serves chunk text."""

    def __init__(self, chunk_dir: Path) -> None:
        self.dir = Path(chunk_dir)
        payload = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
        self.source: str = payload["source"]
        self.class_name: str = payload["class"]
        self.kind: str = payload.get("kind", "em")   # "em" or "phase"; older chunk folders are all EM
        self.entries: list[ChunkEntry] = [
            ChunkEntry(e["name"], e["keyword"], e["role"], e["file"], e["lines"], e["start_line"], e["end_line"],
                       tuple(e.get("aliases", ())))
            for e in payload["chunks"]
        ]
        # Longest key wins, so 'MODULE_CLASS/FAIL_EXPRESSION' beats 'MODULE_CLASS'.
        self._keys: dict[str, ChunkEntry] = {}
        for e in self.entries:
            for key in (e.name, f"{e.keyword}/{e.name}", *e.aliases):
                if key and (key not in self._keys or e.role == "sub"):
                    self._keys[key] = e
        self._text: dict[str, str] = {}

    def by_name(self, name: str) -> ChunkEntry:
        return self._keys[name]

    def resolve(self, block_path: str) -> ChunkEntry | None:
        """Chunk that a ``block_path`` points into, or ``None`` if it points nowhere."""
        parts = block_path.strip().strip("/").split("/")
        for n in range(len(parts), 0, -1):
            hit = self._keys.get("/".join(parts[:n]))
            if hit is not None:
                return hit
        return None

    def text(self, entry: ChunkEntry) -> str:
        if entry.file not in self._text:
            self._text[entry.file] = (self.dir / entry.file).read_text(encoding="utf-8")
        return self._text[entry.file]

    def locate(self, entry: ChunkEntry, needle: str, after: str | None = None) -> tuple[int, int] | None:
        """Source line range of the first occurrence of ``needle`` (raw or ``""``-escaped) in the chunk.

        ``after`` scopes the search to the text following the first occurrence of that marker, so an action id that
        repeats in several steps (``A0020``) is found in the right step.
        """
        text = self.text(entry)
        base = 0
        if after:
            base = text.find(after)
            if base < 0:
                return None
        for cand in (needle, needle.replace('"', '""')):
            i = text.find(cand, base) if cand else -1
            if i >= 0:
                first = text.count("\n", 0, i)
                last = first + cand.count("\n")
                lines = entry.lines
                a = next((lines[k] for k in range(first, -1, -1) if lines[k] is not None), None)
                b = next((lines[k] for k in range(min(last, len(lines) - 1), len(lines)) if lines[k] is not None), None)
                if a is not None and b is not None:
                    return a, b
        return None
