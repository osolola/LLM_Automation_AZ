"""Every FHX file the team has goes through detect, chunk, the code reader and verification."""

import dataclasses
import json
from pathlib import Path

import pytest
from conftest import INPUT, all_files

from src.ingest.detect import detect
from src.ingest.inspect import inspect_fhx
from src.ingest.store import ChunkStore
from src.verify.oracle import build_oracle
from src.verify.suite import verify_all

# (commands or logics, steps, actions, embedded modules) measured from the exports
EM_COUNTS = {
    "_EM-CIPDRN-CL": (3, 7, 23, 1),
    "_EM-TANK-ILD-CL": (5, 14, 75, 2),
    "_EM-SPLY-ILD-CL": (5, 17, 199, 14),
    "_EM-MIXER-ILD-CL": (6, 45, 326, 16),
}
# top-level blocks per file: (MODULE_CLASS or phase classes, FUNCTION_BLOCK_DEFINITION)
BLOCKS = {"_EM-CIPDRN-CL": (2, 10), "_EM-TANK-ILD-CL": (3, 21), "_EM-SPLY-ILD-CL": (6, 24), "_EM-MIXER-ILD-CL": (8, 28), "PH-SEED-XFR": (1, 11)}


@pytest.mark.parametrize("name, kind", all_files())
def test_detect_and_inspect_agree_on_what_the_file_is(name, kind):
    d = detect(INPUT / f"{name}.fhx")
    assert (d.kind, d.name) == (kind, name)
    ins = inspect_fhx(INPUT / f"{name}.fhx")
    assert ins.verdict() == f"{kind} {name}"
    classes, fbd = BLOCKS[name]
    kw = "BATCH_EQUIPMENT_PHASE_CLASS" if kind == "phase" else "MODULE_CLASS"
    assert sum(b.keyword == kw for b in ins.blocks) == classes
    assert sum(b.keyword == "FUNCTION_BLOCK_DEFINITION" for b in ins.blocks) == fbd


@pytest.mark.parametrize("name, kind", all_files())
def test_the_code_reader_builds_and_passes_every_check(chunked, name, kind):
    chunks = chunked(name)
    assert ChunkStore(chunks).kind == kind
    module = build_oracle(chunks)
    assert module.kind == kind
    report, _ = verify_all(module, chunks, None, use_oracle=False)
    assert report.passed, [f"{f.kind} {f.field_path}" for f in report.failures[:5]]
    assert report.checks_run > 100
    if kind == "em":
        cmds, steps, actions, embedded = EM_COUNTS[name]
        assert (len(module.commands), sum(len(c.steps) for c in module.commands),
                sum(len(s.actions) for c in module.commands for s in c.steps), len(module.embedded_modules)) == (cmds, steps, actions, embedded)


def test_the_phase_class_is_read_in_full(chunked):
    if not (INPUT / "PH-SEED-XFR.fhx").exists():
        pytest.skip("PH-SEED-XFR.fhx not present")
    p = build_oracle(chunked("PH-SEED-XFR"))
    assert p.metadata.description == "Seed Bioreactor Transfer Phase" and p.metadata.partners == 0
    assert len(p.parameters) == 17 and {x.direction for x in p.parameters} >= {"INPUT", "OUTPUT"}
    shape = {lg.name: (len(lg.steps), len(lg.transitions), sum(len(s.actions) for s in lg.steps)) for lg in p.logics}
    assert shape == {"RUN_LOGIC": (35, 47, 182), "HOLD_LOGIC": (8, 14, 24), "STOP_LOGIC": (1, 1, 1),
                     "ABORT_LOGIC": (6, 7, 110), "RESTART_LOGIC": (1, 1, 1)}
    assert [lg.name for lg in p.logics] == ["RUN_LOGIC", "HOLD_LOGIC", "STOP_LOGIC", "ABORT_LOGIC", "RESTART_LOGIC"]
    assert len(p.fail_logic) == 6 and p.fail_logic[1].fail_value == "'phase_failures:Operator Unit Hold'"
    assert sum(h.configured for h in p.hold_conditions) == 7 and len(p.hold_conditions) == 16
    assert [s.slot for s in p.sentinels] == [f"SM_{i:02d}" for i in range(1, 8)] and all(s.configured for s in p.sentinels)
    assert [r.name for r in p.phase_references] == ["PH-CELL-MAN-ADD", "PH-SEED-XFR", "PH-PROD-MED-FILL", "PH-PROD-INOC", "PH-PROD-XFR"]
    assert p.alarms == [] and p.history == []


@pytest.mark.parametrize("name, kind", all_files())
def test_every_file_gives_the_same_report_twice_in_code_only_mode(tmp_path, monkeypatch, name, kind):
    """The whole pipeline, no model, no key: two runs must write byte-identical PDFs."""
    import json
    import shutil

    import pypdf

    from src.config import Settings
    from src.pipeline import run_pipeline

    monkeypatch.setenv("DDS_FIXED_DATE", "01-Jan-2026")
    shutil.copy(INPUT / f"{name}.fhx", tmp_path / f"{name}.fhx")
    settings = Settings(base_url="https://genai.rcac.purdue.edu", model_extract_enabled=False)          # code-only: no key, no model
    pdfs = []
    for run in ("a", "b"):
        out = run_pipeline(tmp_path / f"{name}.fhx", name, tmp_path / run, settings)
        pdfs.append(out.with_suffix(".pdf").read_bytes())
        v = json.loads((tmp_path / run / "extracted" / f"{name}.verify.json").read_text())
        assert v["passed"] and v["reader"] == "code" and v["model_cross_check"] is None
    assert pdfs[0] == pdfs[1]
    text = "\n".join(p.extract_text() for p in pypdf.PdfReader(out.with_suffix(".pdf")).pages)
    assert ("6. Phase Classes" if kind == "phase" else "6. Equipment Modules") in text
    assert "Linked composites and module classes" in text and "7. Summary: Trends in the Data" in text


def test_phase_message_actions_are_recognised(chunked):
    if not (INPUT / "PH-SEED-XFR.fhx").exists():
        pytest.skip("PH-SEED-XFR.fhx not present")
    from src.generate.template import action_bullets
    from src.review.deterministic import is_message_only

    p = build_oracle(chunked("PH-SEED-XFR"))
    acts = {a.id: a for s in p.logics[0].steps for a in s.actions}
    run_msg = next(a for s in p.logics[0].steps if s.name == "S0060" for a in s.actions if a.id == "A0010")
    assert is_message_only(run_msg.expression)
    bullets = action_bullets(run_msg)
    assert bullets[0].startswith("Adds 1 to the action counter") and 'Shows the operator message "Acquire Equipments"' in bullets[1]
    assert acts and sum(is_message_only(a.expression) for lg in p.logics for s in lg.steps for a in s.actions) > 0


def test_a_long_flow_chart_is_cut_into_readable_bands_and_every_step_appears_once(chunked):
    if not (INPUT / "PH-SEED-XFR.fhx").exists():
        pytest.skip("PH-SEED-XFR.fhx not present")
    from reportlab.graphics.shapes import String

    from src.report import diagrams as G
    from src.report.graphs import logic_graphs

    store = ChunkStore(chunked("PH-SEED-XFR"))
    p = build_oracle(chunked("PH-SEED-XFR"))
    graphs = logic_graphs(store, p.logics)
    g = graphs["RUN_LOGIC"]
    parts = G.flow_charts(g)
    assert len(parts) == 3 and all(c.startswith("Part ") for c, _ in parts)
    seen = []
    for _, d in parts:
        assert d.height <= G.MAX_HEIGHT + 0.01
        texts = [x.text for x in d.contents if isinstance(x, String)]
        seen += [s.name for s in g.steps if sum(t == s.name or t.startswith(s.name + " ") for t in texts) == 1]
    assert sorted(seen) == sorted(s.name for s in g.steps)            # no step lost, none drawn twice
    layer, back = G._layers(g)
    assert max(layer.values()) < 40 and len(back) == 3                # loops are drawn as loop-backs, not endless layers
    assert len(G.flow_charts(graphs["HOLD_LOGIC"])) == 1


@pytest.mark.parametrize("name, kind", all_files())
def test_a_model_reading_every_file_ships_the_same_report_as_the_code_reading(tmp_path, monkeypatch, chunked, name, kind):
    """A model (here a scripted one that answers from the source) reads each file, code verifies it, and the PDF equals the code-only PDF."""
    import shutil
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fakeall import router
    from fakellm import SETTINGS as FAKE

    from src.config import Settings
    from src.pipeline import run_pipeline

    monkeypatch.setenv("DDS_FIXED_DATE", "01-Jan-2026")
    shutil.copy(INPUT / f"{name}.fhx", tmp_path / f"{name}.fhx")
    only_code = Settings(base_url="https://genai.rcac.purdue.edu", model_extract_enabled=False)
    ref = run_pipeline(tmp_path / f"{name}.fhx", name, tmp_path / "code", only_code).with_suffix(".pdf").read_bytes()
    model = dataclasses.replace(FAKE, model_review_enabled=False)
    out = run_pipeline(tmp_path / f"{name}.fhx", name, tmp_path / "model", model, router(chunked(name)))
    v = json.loads((tmp_path / "model" / "extracted" / f"{name}.verify.json").read_text())
    assert v["passed"] and v["reader"] == "model"
    assert out.with_suffix(".pdf").read_bytes() == ref
