"""Every object needs a provenance that points at a real chunk and a line range inside it."""

from __future__ import annotations

from src.ingest.store import ChunkStore
from src.schemas import Provenance
from src.schemas.source import Strict
from src.verify.report import VerifyReport
from src.verify.walk import iter_provenance


def check_one(r: VerifyReport, path: str, p: Provenance, store: ChunkStore) -> None:
    e = store.resolve(p.block_path) if p.block_path.strip() else None
    r.check(e is not None, "provenance", path, "block_path resolves to a chunk", p.block_path)
    if e is None:
        return
    if p.chunk_file is not None:
        r.check(p.chunk_file == e.file, "provenance", f"{path}.chunk_file", e.file, p.chunk_file, e.file)
    if p.start_line is not None and p.end_line is not None:
        ok = p.start_line <= p.end_line and e.start_line <= p.start_line and p.end_line <= e.end_line
        r.check(ok, "provenance", f"{path}.lines", f"lines inside {e.start_line}-{e.end_line}", f"{p.start_line}-{p.end_line}", e.file)


def verify_provenance(module: Strict, store: ChunkStore) -> VerifyReport:
    r = VerifyReport()
    for path, p in iter_provenance(module):
        check_one(r, path, p, store)
    return r
