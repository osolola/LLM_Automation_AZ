"""The full extraction verification suite, in one call."""

from __future__ import annotations

from pathlib import Path

from src.ingest.store import ChunkStore
from src.verify.compare import compare_to_oracle
from src.verify.coverage import load_key, verify_coverage
from src.verify.oracle import build_oracle
from src.verify.provenance import verify_provenance
from src.verify.report import VerifyReport
from src.verify.verbatim import verify_extraction, verify_phase


def verify_all(module, chunk_dir: Path, key_path: Path | None, *, use_oracle: bool = True) -> tuple[VerifyReport, list[str]]:
    """Run every check. Returns the report and human-readable notes about checks that were skipped.

    The answer key describes one class; for any other class the key-based coverage check is skipped (the
    verbatim, provenance and oracle checks still run) rather than failing on a mismatched key.
    """
    store, notes = ChunkStore(chunk_dir), []
    verbatim = verify_phase(module, store) if module.kind == "phase" else verify_extraction(module, store)
    report = verbatim.merge(verify_provenance(module, store))
    key = load_key(key_path) if key_path and key_path.exists() else None
    if key and key.get("module") == module.metadata.name:
        report.merge(verify_coverage(module, key))
    else:
        notes.append("answer-key coverage skipped: no answer key for this class")
    if use_oracle:
        report.merge(compare_to_oracle(module, build_oracle(chunk_dir)))
    return report, notes
