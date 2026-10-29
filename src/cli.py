"""Command line entry point (`dds`). Every command is a stub until its build step lands."""

from __future__ import annotations

from pathlib import Path

import typer

app = typer.Typer(help="DeltaV FHX to DDS specification pipeline.", no_args_is_help=True)


def _not_implemented() -> None:
    typer.echo("not implemented")
    raise typer.Exit(code=1)


@app.command()
def ping(
    timeout: float = typer.Option(120.0, "--timeout", help="Seconds to wait for each call before giving up on that model."),
) -> None:
    """Call every configured model and report transport, constrained-output and tool support."""
    import dataclasses

    from src.config import load_settings
    from src.llm.client import LLMClient, LLMError

    settings = dataclasses.replace(load_settings(), timeout_s=timeout)
    client = LLMClient(settings)
    probe = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
    models = {settings.model_extract, settings.model_generate, settings.model_logic, settings.model_review} - {""}
    try:
        available = client.list_models()
        typer.echo(f"{len(available)} models advertised by the endpoint")
        for m in sorted(models - set(available)):
            typer.echo(f"WARNING: {m} is not in the endpoint's model list")
    except Exception as exc:  # noqa: BLE001  (listing is informational)
        typer.echo(f"could not list models: {exc}")
    typer.echo(f"{'model':<28}{'transport':<10}{'constrained':<13}{'tools':<7}{'ms':>7}  response")
    for m in sorted(models):
        try:
            r = client.complete("Reply with the single word OK", model=m, stage="ping", max_retries=1)
            c = client.complete('Return {"ok": true}', model=m, schema=probe, stage="ping", max_retries=1)
            tools = client.supports_tools(m) if r.transport == "openai" else False
            typer.echo(f"{m:<28}{r.transport:<10}{str(c.constrained and c.parsed is not None):<13}{str(tools):<7}{r.latency_ms:>7}  {r.text[:40]!r}")
        except LLMError as exc:
            typer.echo(f"{m:<28}FAILED within {timeout:.0f}s: {str(exc)[:100]}")


@app.command()
def chunk(
    input: Path = typer.Option(..., "--input", help="Path to the .fhx export."),
    class_name: str = typer.Option(..., "--class", help="NAME of the MODULE_CLASS to document."),
    out: Path = typer.Option(Path("data/chunks"), "--out", help="Directory for chunk files and index.json."),
) -> None:
    """Split an FHX export into small labeled blocks plus a name -> block index."""
    from src.ingest.chunk import run_chunker
    from src.ingest.splitter import ChunkerError

    try:
        run = run_chunker(input, class_name, out)
    except ChunkerError as exc:
        typer.echo(f"chunker error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    cs = run.chunkset
    typer.echo(f"Decoded as {run.decode.encoding} (original line endings: {run.decode.original_line_ending})")
    typer.echo(f"Top-level blocks: {run.total_blocks}  (library: {len(cs.library)}, enumerations: {len(cs.enumerations)})")
    saved = run.target_chars_before - run.target_chars_after
    typer.echo(f"Target {class_name}: {run.target_chars_before:,} -> {run.target_chars_after:,} chars after stripping ({saved:,} removed)")
    typer.echo("Sub-chunks: " + ", ".join(f"{s.id} ({len(s.text):,})" for s in run.subchunks))
    typer.echo("Top 10 chunks by size:")
    for e in sorted(run.index, key=lambda e: -e["char_count"])[:10]:
        typer.echo(f"  {e['char_count']:>9,}  ~{e['est_tokens']:>7,} tok  {e['keyword']}  {e['name']}")
    typer.echo(f"Wrote {len(run.index)} chunks and index.json to {out}")


@app.command()
def schema(out: Path = typer.Option(Path("contracts"), "--out", help="Directory for the JSON Schema files.")) -> None:
    """Write the JSON Schema contracts for the Python team (input) and the web team (output)."""
    import json

    from src.schemas import EquipmentModule, SpecDraft

    out.mkdir(parents=True, exist_ok=True)
    for model, fname in ((EquipmentModule, "em_module.schema.json"), (SpecDraft, "spec_draft.schema.json")):
        (out / fname).write_text(json.dumps(model.model_json_schema(), indent=2) + "\n")
        typer.echo(f"Wrote {out / fname}")


def _module_paths(module: str, data: Path) -> dict[str, Path]:
    return {"module": data / "extracted" / f"{module}.json", "verify": data / "extracted" / f"{module}.verify.json",
            "chunks": data / "chunks"}


@app.command()
def extract(
    module: str = typer.Option(..., "--module", help="Module class name, e.g. _EM-CIPDRN-CL."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
) -> None:
    """Extract an EquipmentModule from the chunks with the LLM (transcription only)."""
    import json

    from src.config import load_settings
    from src.extract.runner import extract_module
    from src.ingest.store import ChunkStore
    from src.llm.client import LLMClient

    paths = _module_paths(module, data)
    settings = load_settings()
    store = ChunkStore(paths["chunks"])
    typer.echo(f"{'section':<30}{'model':<26}{'attempts':>8}{'tokens(p/c)':>14}{'ms':>8}  result")

    def show(s):
        typer.echo(f"{s.section:<30}{s.model:<26}{s.attempts:>8}{f'{s.prompt_tokens}/{s.completion_tokens}':>14}{s.latency_ms:>8}  "
                   f"{'pass' if s.ok else 'FAIL ' + s.error[:80]}")

    res = extract_module(store, LLMClient(settings), settings, show)
    if res.module is None or not res.ok:
        typer.echo("extraction incomplete: no module written", err=True)
        raise typer.Exit(code=1)
    paths["module"].parent.mkdir(parents=True, exist_ok=True)
    paths["module"].write_text(res.module.model_dump_json(indent=2), encoding="utf-8")
    snap_path = paths["module"].with_suffix(".snaps.json")
    snap_path.write_text(json.dumps([sn.to_dict() for sn in res.snaps], indent=2), encoding="utf-8")
    typer.echo(f"Wrote {paths['module']}")
    typer.echo(f"{len(res.snaps)} near-copy values were replaced by the exact source text (audit: {snap_path})")


@app.command()
def verify(
    module: str = typer.Option(..., "--module", help="Module class name."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
    key: Path = typer.Option(Path("eval/answer_key.yaml"), "--key", help="Answer key YAML."),
    oracle: bool = typer.Option(True, "--oracle/--no-oracle", help="Also diff against the code-built oracle."),
) -> None:
    """Verify extracted values against the chunks. Pure code; exits non-zero on any failure."""
    import json

    from src.schemas import EquipmentModule
    from src.verify.suite import verify_all

    paths = _module_paths(module, data)
    em = EquipmentModule.model_validate_json(paths["module"].read_text(encoding="utf-8"))
    report, notes = verify_all(em, paths["chunks"], key, use_oracle=oracle)
    for n in notes:
        typer.echo(f"note: {n}")
    paths["verify"].write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    typer.echo(f"{report.checks_run} checks, {len(report.failures)} failures")
    for f in report.failures[:50]:
        typer.echo(f"  [{f.kind}] {f.field_path}: expected {f.expected[:70]!r}, found {f.found[:70]!r}")
    if len(report.failures) > 50:
        typer.echo(f"  ... and {len(report.failures) - 50} more (see {paths['verify']})")
    raise typer.Exit(code=0 if report.passed else 1)


@app.command()
def generate(
    module: str = typer.Option(..., "--module", help="Module class name."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
) -> None:
    """Write sections 6.1.5 to 6.1.7 from the verified extracted JSON (never from chunks)."""
    from src.config import load_settings
    from src.generate.runner import generate_draft
    from src.llm.client import LLMClient
    from src.schemas import EquipmentModule

    src = data / "extracted" / f"{module}.json"
    em = EquipmentModule.model_validate_json(src.read_text(encoding="utf-8"))
    settings = load_settings()

    def show(name: str, calls: int, problems: list[str]) -> None:
        typer.echo(f"{name:<28}calls={calls}  {'pass' if not problems else 'NEEDS REVIEW: ' + problems[0][:90]}")

    draft = generate_draft(em, LLMClient(settings), settings, show)
    out = data / "generated" / f"{module}.draft.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
    typer.echo(f"Wrote {out} ({sum(len(s.sentences) for s in draft.sections)} sentences, {len(draft.flags)} flags)")


@app.command()
def review(
    module: str = typer.Option(..., "--module", help="Module class name."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
    allow_same_family: bool = typer.Option(False, "--allow-same-family", help="Only for experiments: reviewer and generator may match."),
) -> None:
    """Add review flags (code first, then a different-family model) to the generated draft."""
    from src.config import load_settings
    from src.llm.client import LLMClient
    from src.review.runner import ReviewerFamilyError, review_draft
    from src.schemas import EquipmentModule, SpecDraft

    settings = load_settings()
    em = EquipmentModule.model_validate_json((data / "extracted" / f"{module}.json").read_text(encoding="utf-8"))
    draft = SpecDraft.model_validate_json((data / "generated" / f"{module}.draft.json").read_text(encoding="utf-8"))
    try:
        reviewed = review_draft(draft, em, LLMClient(settings), settings, allow_same_family=allow_same_family)
    except ReviewerFamilyError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    out = data / "generated" / f"{module}.reviewed.json"
    out.write_text(reviewed.model_dump_json(indent=2), encoding="utf-8")
    for f in reviewed.flags:
        typer.echo(f"  [{f.source}/{f.category}] {f.id}: {f.summary}")
    typer.echo(f"Wrote {out} ({len(reviewed.flags)} flags)")


@app.command()
def assemble(
    module: str = typer.Option(..., "--module", help="Module class name."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
    provenance: str = typer.Option("endnote", "--provenance", help="inline: tags in the text; endnote: traceability table per section."),
    merge: Path = typer.Option(None, "--merge", help="Existing fhx2dds .docx to append our sections to."),
    instances: str = typer.Option(None, "--instances", help="Instances file name for the footer."),
) -> None:
    """Build the Word document from the reviewed (or, failing that, the generated) draft."""
    import json

    from src.assemble.docx_builder import build_docx
    from src.schemas import SpecDraft

    if provenance not in ("inline", "endnote"):
        typer.echo("--provenance must be inline or endnote", err=True)
        raise typer.Exit(code=2)
    gen = data / "generated"
    src = gen / f"{module}.reviewed.json"
    if not src.exists():
        src = gen / f"{module}.draft.json"
        typer.echo(f"No reviewed draft found; using {src.name} (no review flags)")
    draft = SpecDraft.model_validate_json(src.read_text(encoding="utf-8"))
    try:
        fhx = json.loads((data / "chunks" / "index.json").read_text(encoding="utf-8"))["source"]
    except OSError:
        fhx = f"{module}.fhx"
    out, notice = build_docx(draft, data / "output" / f"DDS_Section6_{module}.docx", fhx_name=fhx, instances=instances,
                             mode=provenance, merge_into=merge)  # type: ignore[arg-type]
    if notice:
        typer.echo(notice)
    typer.echo(f"Wrote {out}")


@app.command()
def run(
    input: Path = typer.Option(..., "--input", help="Path to the .fhx export."),
    class_name: str = typer.Option(..., "--class", help="NAME of the MODULE_CLASS to document."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root."),
    provenance: str = typer.Option("endnote", "--provenance", help="inline or endnote."),
    merge: Path = typer.Option(None, "--merge", help="Existing fhx2dds .docx to append to."),
) -> None:
    """fhx -> .docx in one command: chunk, extract, verify, generate, review, assemble. Stops at the first failing stage."""
    from src.config import load_settings
    from src.llm.client import LLMClient
    from src.pipeline import STAGES, PipelineError, run_pipeline

    settings = load_settings()
    seen: set[str] = set()

    def show(stage: str, frac: float) -> None:
        if stage != "done" and stage not in seen:
            seen.add(stage)
            typer.echo(f"== stage {STAGES.index(stage) + 1}/{len(STAGES)}: {stage}")

    try:
        out = run_pipeline(input, class_name, data, settings, LLMClient(settings), progress=show, provenance=provenance, merge=merge)
    except PipelineError as exc:
        typer.echo(f"stage {exc.stage} failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Wrote {out}")


@app.command()
def bakeoff(
    config: Path = typer.Option(Path("eval/bakeoff.yaml"), "--config", help="Bake-off matrix YAML."),
    data: Path = typer.Option(Path("data"), "--data", help="Data root (needs data/chunks)."),
    key: Path = typer.Option(Path("eval/answer_key.yaml"), "--key", help="Answer key."),
    runs: int = typer.Option(None, "--runs", help="Override runs per cell."),
    out: Path = typer.Option(Path("eval/results"), "--out", help="Results directory."),
    tasks: str = typer.Option(None, "--tasks", help="Only these tasks, comma-separated prefixes, e.g. C,D."),
) -> None:
    """Run the model bake-off and write eval/results/<date>_bakeoff.{json,md}."""
    from eval.run_bakeoff import run_bakeoff
    from src.config import load_settings
    from src.llm.client import LLMClient

    jp, mp = run_bakeoff(config, data / "chunks", LLMClient(load_settings(), cache=False), key, out, runs, progress=typer.echo,
                           only_tasks=tasks.split(",") if tasks else None)
    typer.echo(f"Wrote {jp} and {mp}")



@app.command()
def openapi(out: Path = typer.Option(Path("contracts/openapi.json"), "--out", help="Where to write the OpenAPI document.")) -> None:
    """Write the API's OpenAPI document for the web team."""
    import json

    from src.api import app as api

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(api.openapi(), indent=2) + "\n")
    typer.echo(f"Wrote {out}")


@app.command()
def serve(
    port: int = typer.Option(8000, "--port", help="Port to listen on."),
    open_browser: bool = typer.Option(False, "--open", help="Open the page in your browser."),
) -> None:
    """Run the upload page and API on this machine (localhost only). Stop it with Ctrl+C."""
    import threading
    import webbrowser

    import uvicorn

    url = f"http://127.0.0.1:{port}/"
    typer.echo(f"DeltaV report app: {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("src.api:app", host="127.0.0.1", port=port, log_level="warning")
