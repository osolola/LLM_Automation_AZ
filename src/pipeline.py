"""fhx -> docx in one call. Used by `dds run` and the API so the two cannot diverge."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from src.assemble.docx_builder import build_docx
from src.config import Settings
from src.extract.phase_runner import extract_phase, planned_sections
from src.extract.runner import extract_module, planned_em_sections
from src.generate.runner import generate_draft
from src.generate.template import template_draft
from src.ingest.chunk import run_chunker
from src.ingest.splitter import ChunkerError
from src.ingest.store import ChunkStore
from src.llm.client import LLMClient
from src.review.runner import review_draft
from src.verify.oracle import build_oracle
from src.verify.suite import verify_all

STAGES = ["chunk", "extract", "verify", "generate", "review", "assemble"]


class PipelineError(RuntimeError):
    @property
    def exit_code(self) -> int:
        """2 when the input could not be read at all (nothing to fix in the pipeline), 1 for a failed check."""
        return 2 if self.stage == "chunk" else 1

    def __init__(self, stage: str, detail: str, details: list[str] | None = None) -> None:
        self.stage = stage
        self.details = details or []   # e.g. the individual verification failures, for the UI
        super().__init__(f"{stage}: {detail}")


def run_pipeline(
    input_path: Path, class_name: str, data: Path, settings: Settings, client: LLMClient | None = None, *,
    progress: Callable[[str, float], None] | None = None, provenance: str = "endnote", merge: Path | None = None,
    instances: str | None = None, key_path: Path = Path("eval/answer_key.yaml"),
    detail: Callable[[str], None] | None = None,
) -> Path:
    """Run all six stages for ``class_name`` and return the path of the .docx.

    ``progress(stage, fraction_done)`` is called when each stage starts. Raises :class:`PipelineError` naming the
    failing stage; nothing downstream of a failed stage runs.
    """
    from src.schemas import SpecDraft

    if client is not None:
        client.on_wait = detail  # let the UI show 'waiting on a rate limit' instead of looking frozen

    def at(i: int) -> None:
        if progress:
            progress(STAGES[i], i / len(STAGES))

    at(0)
    chunk_dir = data / "chunks" / class_name   # one folder per class so runs never overwrite each other
    try:
        run_chunker(input_path, class_name, chunk_dir)
    except ChunkerError as exc:
        raise PipelineError("chunk", str(exc)) from exc

    at(1)
    store = ChunkStore(chunk_dir)
    (data / "extracted").mkdir(parents=True, exist_ok=True)
    snaps: list = []
    if settings.model_extract_enabled:
        # The model reads the file. Code then reads it independently and the two must agree: that is what lets a model's output ship.
        if client is None:
            raise PipelineError("extract", "the model reads the file but no model client was given (set GENAI_API_KEY, or GENAI_MODEL_EXTRACT_ENABLED=0 for code-only)")
        done_sections = [0]
        phase = store.kind == "phase"
        total = planned_sections(store) if phase else planned_em_sections(store)

        def on_section(stat) -> None:
            done_sections[0] += 1
            if detail:
                detail(f"the model has read {done_sections[0]} of {total} parts of the file")

        res = (extract_phase if phase else extract_module)(store, client, settings, on_section)
        snaps = res.snaps
        (data / "extracted" / f"{class_name}.snaps.json").write_text(json.dumps([sn.to_dict() for sn in snaps], indent=2), encoding="utf-8")
        if res.module is None:
            bad = ", ".join(x.section for x in res.stats if not x.ok)
            raise PipelineError("extract", f"parts failed after retries: {bad}", [f"{x.section}: {x.error[:200]}" for x in res.stats if not x.ok])
        module = res.module
        (data / "extracted" / f"{class_name}.code.json").write_text(build_oracle(chunk_dir).model_dump_json(indent=2), encoding="utf-8")
    else:
        module = build_oracle(chunk_dir)    # code-only mode: exact, deterministic, no model
    (data / "extracted" / f"{class_name}.json").write_text(module.model_dump_json(indent=2), encoding="utf-8")

    at(2)
    # Model reading: verbatim + provenance + answer key + a diff against the code reader. Code-only: the diff would compare the reader to itself.
    report, _ = verify_all(module, chunk_dir, key_path, use_oracle=settings.model_extract_enabled)
    cross = ({"enabled": True, "model": settings.model_extract, "differences": [], "sections_failed": [], "agrees": report.passed}
             if settings.model_extract_enabled else None)
    result = report.to_dict() | {"reader": "model" if settings.model_extract_enabled else "code", "model_cross_check": cross,
                                 "values_snapped_to_source": len(snaps)}
    (data / "extracted" / f"{class_name}.verify.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not report.passed:
        f = report.failures[0]
        lines = [f"[{x.kind}] {x.field_path}: expected {x.expected[:90]!r}, found {x.found[:90]!r}" for x in report.failures[:25]]
        raise PipelineError("verify", f"{len(report.failures)} verification failures, first: [{f.kind}] {f.field_path}", lines)

    at(3)
    gen_done = [0]

    def on_part(name: str, calls: int, problems: list[str]) -> None:
        gen_done[0] += 1
        if detail:
            detail(f"wrote {gen_done[0]} of 7 text parts")

    if settings.llm_prose and client is None:
        raise PipelineError("generate", "model-written text is on but no model client was given (is GENAI_API_KEY set?)")
    draft = generate_draft(module, client, settings, on_part) if settings.llm_prose else template_draft(module)
    (data / "generated").mkdir(parents=True, exist_ok=True)
    (data / "generated" / f"{class_name}.draft.json").write_text(draft.model_dump_json(indent=2), encoding="utf-8")

    at(4)
    if settings.model_review_enabled and client is None:
        raise PipelineError("review", "model review is on but no model client was given (is GENAI_API_KEY set?)")
    reviewed: SpecDraft = review_draft(draft, module, client, settings)
    (data / "generated" / f"{class_name}.reviewed.json").write_text(reviewed.model_dump_json(indent=2), encoding="utf-8")

    at(5)
    from src.chat.answer import facts_path, write_facts
    from src.chat.index import build_index
    write_facts(build_index(module, reviewed, store), facts_path(data, class_name))   # what the chat panel searches (code only, no model)
    from src.report.classparams import class_parameter_rows, embedded_parameter_instance_count
    from src.report.linked import linked_rows, template_count
    if module.kind == "phase":
        from src.report.graphs import logic_graphs
        from src.report.pdf_phase import build_phase_pdf
        out, _ = build_docx(reviewed, data / "output" / f"DDS_PhaseClass_{class_name}.docx", fhx_name=input_path.name, instances=instances, mode=provenance,
                            merge_into=merge, title=f"Detailed Design Specification, Phase Class: {class_name}")  # type: ignore[arg-type]
        build_phase_pdf(reviewed, module, out.with_suffix(".pdf"), source_name=input_path.name, class_rows=class_parameter_rows(store),
                        non_class_instances=embedded_parameter_instance_count(store), graphs=logic_graphs(store, module.logics),
                        linked=linked_rows(store), templates=template_count(store))
    else:
        from src.report.graphs import command_graphs
        from src.report.pdf import build_pdf
        out, _ = build_docx(reviewed, data / "output" / f"DDS_Section6_{class_name}.docx", fhx_name=input_path.name,
                            instances=instances, mode=provenance, merge_into=merge)  # type: ignore[arg-type]
        build_pdf(reviewed, module, out.with_suffix(".pdf"), source_name=input_path.name, snaps=len(snaps),
                  class_rows=class_parameter_rows(store), non_class_instances=embedded_parameter_instance_count(store),
                  graphs=command_graphs(store, module), linked=linked_rows(store), templates=template_count(store))
    if progress:
        progress("done", 1.0)
    return out
