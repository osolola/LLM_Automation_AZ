import ast

import pytest
from conftest import ROOT, needs_fhx
from fakegen import FakeWriter
from fakellm import SETTINGS

from src.generate.runner import generate_draft
from src.schemas import SpecDraft
from src.verify.oracle import build_oracle
from src.verify.prose import verify_prose
from src.verify.semantic import first_match_stated

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def module(chunk_dir):
    return build_oracle(chunk_dir)


def run(module, tmp_path, mutate=None):
    w = FakeWriter(module, mutate)
    return generate_draft(module, w.client(tmp_path), SETTINGS), w


def test_grounded_draft_has_all_sections_provenance_and_no_flags(module, tmp_path):
    draft, _ = run(module, tmp_path)
    assert isinstance(draft, SpecDraft) and "DRAFT" in draft.status
    assert [s.number for s in draft.sections] == ["6.1.5", "6.1.6", "6.1.7"]
    assert draft.flags == [] and not any(s.needs_review for s in draft.sections)
    for sec in draft.sections:
        assert sec.sentences
        assert all(s.provenance for s in sec.sentences)
        assert verify_prose(sec, module).passed
    text = " ".join(s.text for s in draft.sections[1].sentences)
    for a in module.alarms:
        assert a.parameter in text
    assert first_match_stated(text)
    assert draft.model_versions == {"generate": "fake-generate", "logic": "fake-logic"}


def test_three_command_paragraphs(module, tmp_path):
    draft, _ = run(module, tmp_path)
    sec = draft.sections[0]
    assert len({s.paragraph for s in sec.sentences}) == 3


def test_invented_acronym_is_retried_with_the_specific_failure_then_flagged(module, tmp_path):
    def bad(prompt, out):
        if "Part B" in prompt:
            out["paragraphs"][0][0]["text"] = "Alarm MODULE_ALM is raised by the PLC watchdog. [ALARMS/MODULE_ALM]"
        return out

    draft, w = run(module, tmp_path, bad)
    retry_prompts = [p for p in w.prompts if "Problems found" in p]
    assert retry_prompts and "PLC" in retry_prompts[0]
    sec = draft.sections[1]
    assert sec.needs_review
    assert any(f.id == "GEN-6.1.6-alarms" for f in draft.flags)
    assert not any(w in f.summary.lower() for f in draft.flags for w in ("bug", "error", "wrong", "incorrect"))


def test_missing_provenance_tag_is_caught(module, tmp_path):
    def bad(prompt, out):
        if "6.1.7" in prompt:
            out["paragraphs"][0][0]["text"] = "This class is described as CIP Drain Class Equipment Module."
        return out

    draft, w = run(module, tmp_path, bad)
    assert any("lacks a provenance tag" in p for p in w.prompts if "Problems found" in p)
    assert draft.sections[2].needs_review


def test_fail_logic_without_first_match_statement_is_rejected(module, tmp_path):
    def bad(prompt, out):
        if "Part A" in prompt:
            out["paragraphs"][0][0]["text"] = "Any of these conditions causes a failure. [MODULE_CLASS/FAIL_EXPRESSION]"
        return out

    draft, w = run(module, tmp_path, bad)
    assert any("stops at the first matching" in p for p in w.prompts if "Problems found" in p)
    assert draft.sections[1].needs_review


def test_hallucinated_number_is_caught(module, tmp_path):
    def bad(prompt, out):
        if "6.1.7" in prompt:
            out["paragraphs"][0][0]["text"] = "This class scans every 97 seconds. [HEADER]"
        return out

    _, w = run(module, tmp_path, bad)
    assert any("prose_number" in p and "97" in p for p in w.prompts if "Problems found" in p)


def test_generation_reads_no_files(module, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no data/ here: any attempt to open a chunk would fail
    draft, _ = run(module, tmp_path / "logs")
    assert draft.sections


def test_generate_package_cannot_import_ingest_or_name_chunk_paths():
    for f in (ROOT / "src" / "generate").glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("src.ingest"), f"{f.name} imports {node.module}"
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("src.ingest") for a in node.names)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "data/chunks" not in node.value and "ChunkStore" not in node.value, f.name
