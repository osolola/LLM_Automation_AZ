"""fhx -> docx in one call. Used by `dds run` and the API so the two cannot diverge."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from src.assemble.docx_builder import build_docx
from src.config import Settings
from src.extract.runner import extract_module, fail_branch_specs
from src.generate.runner import generate_draft
from src.ingest.chunk import run_chunker
from src.ingest.store import ChunkStore
from src.llm.client import LLMClient
from src.review.runner import review_draft
from src.verify.suite import verify_all

STAGES = ["chunk", "extract", "verify", "generate", "review", "assemble"]


class PipelineError(RuntimeError):
    def __init__(self, stage: str, detail: str, details: list[str] | None = None) -> None:
        self.stage = stage
        self.details = details or []   # e.g. the individual verification failures, for the UI
        super().__init__(f"{stage}: {detail}")


def run_pipeline(
    input_path: Path, class_name: str, data: Path, settings: Settings, client: LLMClient, *,
    progress: Callable[[str, float], None] | None = None, provenance: str = "endnote", merge: Path | None = None,
    instances: str | None = None, key_path: Path = Path("eval/answer_key.yaml"),
    detail: Callable[[str], None] | None = None,
) -> Path:
    """Run all six stages for ``class_name`` and return the path of the .docx.

    ``progress(stage, fraction_done)`` is called when each stage starts. Raises :class:`PipelineError` naming the
    failing stage; nothing downstream of a failed stage runs.
    """
    from src.schemas import EquipmentModule, SpecDraft

    client.on_wait = detail  # let the UI show 'waiting on a rate limit' instead of looking frozen

    def at(i: int) -> None:
        if progress:
            progress(STAGES[i], i / len(STAGES))

    at(0)
    chunk_dir = data / "chunks"
    run_chunker(input_path, class_name, chunk_dir)

    at(1)
    done_sections = [0]
    total_sections = [1]

    def on_section(stat) -> None:
        done_sections[0] += 1
        if detail:
            detail(f"read {done_sections[0]} of {total_sections[0]} sections of the file")

    store = ChunkStore(chunk_dir)
    total_sections[0] = 2 + len([e for e in store.entries if e.name.startswith("COMMAND_")]) + 3 + sum(
        1 for e in store.entries if e.role == "sub" and e.keyword == "MODULE_BLOCK") + len(fail_branch_specs(store))
    res = extract_module(store, client, settings, on_section)
    if not res.ok or res.module is None:
        bad = ", ".join(s.section for s in res.stats if not s.ok)
        raise PipelineError("extract", f"sections failed after retries: {bad}", [f"{x.section}: {x.error[:200]}" for x in res.stats if not x.ok])
    (data / "extracted").mkdir(parents=True, exist_ok=True)
    (data / "extracted" / f"{class_name}.json").write_text(res.module.model_dump_json(indent=2), encoding="utf-8")
    (data / "extracted" / f"{class_name}.snaps.json").write_text(json.dumps([sn.to_dict() for sn in res.snaps], indent=2), encoding="utf-8")

    at(2)
    report, _ = verify_all(res.module, chunk_dir, key_path)
    (data / "extracted" / f"{class_name}.verify.json").write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    if not report.passed:
        f = report.failures[0]
        lines = [f"[{x.kind}] {x.field_path}: expected {x.expected[:90]!r}, found {x.found[:90]!r}" for x in report.failures[:25]]
        raise PipelineError("verify", f"{len(report.failures)} verification failures, first: [{f.kind}] {f.field_path}", lines)
    module = EquipmentModule.model_validate_json((data / "extracted" / f"{class_name}.json").read_text(encoding="utf-8"))

    at(3)
    gen_done = [0]

    def on_part(name: str, calls: int, problems: list[str]) -> None:
        gen_done[0] += 1
        if detail:
            detail(f"wrote {gen_done[0]} of 7 text parts")

    draft = generate_draft(module, client, settings, on_part)
    (data / "generated").mkdir(parents=True, exist_ok=True)
    (data / "generated" / f"{class_name}.draft.json").write_text(draft.model_dump_json(indent=2), encoding="utf-8")

    at(4)
    reviewed: SpecDraft = review_draft(draft, module, client, settings)
    (data / "generated" / f"{class_name}.reviewed.json").write_text(reviewed.model_dump_json(indent=2), encoding="utf-8")

    at(5)
    out, _ = build_docx(reviewed, data / "output" / f"DDS_Section6_{class_name}.docx", fhx_name=input_path.name,
                        instances=instances, mode=provenance, merge_into=merge)  # type: ignore[arg-type]
    from src.report.classparams import class_parameter_rows, embedded_parameter_instance_count
    from src.report.pdf import build_pdf
    build_pdf(reviewed, module, out.with_suffix(".pdf"), source_name=input_path.name, snaps=len(res.snaps),
              class_rows=class_parameter_rows(store), non_class_instances=embedded_parameter_instance_count(store))
    if progress:
        progress("done", 1.0)
    return out
