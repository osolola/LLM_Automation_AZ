"""Every object needs a provenance that points at a real chunk and a line range inside it."""

from __future__ import annotations

from src.ingest.store import ChunkStore
from src.schemas import EquipmentModule, Provenance
from src.verify.report import VerifyReport


def iter_provenance(module: EquipmentModule):
    """Yield ``(field_path, Provenance)`` for every object in the module."""
    yield "metadata", module.metadata.provenance
    for i, c in enumerate(module.commands):
        yield f"commands[{i}]", c.provenance
        for j, s in enumerate(c.steps):
            yield f"commands[{i}].steps[{j}]", s.provenance
            for k, a in enumerate(s.actions):
                yield f"commands[{i}].steps[{j}].actions[{k}]", a.provenance
        for j, t in enumerate(c.transitions):
            yield f"commands[{i}].transitions[{j}]", t.provenance
    for name in ("alarms", "monitors", "history", "embedded_modules", "fail_logic"):
        for i, o in enumerate(getattr(module, name)):
            yield f"{name}[{i}]", o.provenance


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


def verify_provenance(module: EquipmentModule, store: ChunkStore) -> VerifyReport:
    r = VerifyReport()
    for path, p in iter_provenance(module):
        check_one(r, path, p, store)
    return r
