from datetime import date

import pytest
from conftest import needs_fhx
from docx import Document
from fakegen import FakeWriter
from fakellm import SETTINGS

from src.assemble.docx_builder import DOC_ID, build_docx
from src.generate.runner import generate_draft
from src.verify.oracle import build_oracle

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def draft(chunk_dir, tmp_path_factory):
    m = build_oracle(chunk_dir)
    d = generate_draft(m, FakeWriter(m).client(tmp_path_factory.mktemp("g")), SETTINGS)
    from src.review.deterministic import module_flags
    return d.model_copy(update={"flags": module_flags(m)})


def text_of(path):
    d = Document(str(path))
    return d, "\n".join(p.text for p in d.paragraphs)


def test_endnote_mode_strips_tags_from_body_and_adds_traceability(draft, tmp_path):
    out, notice = build_docx(draft, tmp_path / "a.docx", fhx_name="_EM-CIPDRN-CL.fhx", instances="instances.csv", mode="endnote", today=date(2026, 10, 20))
    d, body = text_of(out)
    assert notice == ""
    heads = [p.text for p in d.paragraphs if p.style.name.startswith("Heading")]
    assert "6.1.5 Command Descriptions" in heads and "6.1.6 Failure and Alarm Behavior" in heads
    assert "6.1.7 Operation Overview" in heads and "Appendix A: Review Flags" in heads
    assert "[COMMAND_" not in body and "<think" not in body and '{"' not in body
    assert "DRAFT for engineer review" in body
    sec = d.sections[0]
    assert sec.header.paragraphs[0].text == DOC_ID
    foot = "\n".join(p.text for p in sec.footer.paragraphs)
    assert "Generated 20-Oct-2026 by dds-pipeline from _EM-CIPDRN-CL.fhx, instances.csv" in foot and "Page" in foot
    tables = d.tables
    assert len(tables) == 4                      # 3 traceability tables + Appendix A
    appx = tables[-1]
    assert [c.text for c in appx.rows[0].cells] == ["ID", "Category", "Question", "Provenance"]
    assert len(appx.rows) == 1 + len(draft.flags)
    assert any("DUP-CLOSED-CIP" == r.cells[0].text for r in appx.rows)
    assert any("COMMAND_00002" in r.cells[2].text for r in tables[0].rows[1:])


def test_inline_mode_keeps_tags_in_the_text(draft, tmp_path):
    out, _ = build_docx(draft, tmp_path / "b.docx", fhx_name="x.fhx", mode="inline")
    d, body = text_of(out)
    assert "[COMMAND_00002/S0010/A0020]" in body
    assert len(d.tables) == 1


def test_merge_appends_to_an_existing_document_or_falls_back(draft, tmp_path):
    base = Document()
    base.add_paragraph("EXISTING FHX2DDS CONTENT 6.1.1")
    base.save(str(tmp_path / "base.docx"))
    out, notice = build_docx(draft, tmp_path / "m.docx", fhx_name="x.fhx", merge_into=tmp_path / "base.docx")
    _, body = text_of(out)
    assert "EXISTING FHX2DDS CONTENT 6.1.1" in body and "6.1.5 Command Descriptions" in body and notice == ""
    out2, notice2 = build_docx(draft, tmp_path / "n.docx", fhx_name="x.fhx", merge_into=tmp_path / "missing.docx")
    assert "not found" in notice2 and "6.1.5 Command Descriptions" in text_of(out2)[1]


def test_table_style_header_shaded_and_arial_10(draft, tmp_path):
    out, _ = build_docx(draft, tmp_path / "s.docx", fhx_name="x.fhx")
    t = Document(str(out)).tables[-1]
    xml = t._tbl.xml
    assert 'w:fill="BFBFBF"' in xml and 'w:val="single"' in xml
    run = t.rows[1].cells[0].paragraphs[0].runs[0]
    assert run.font.name == "Arial" and run.font.size.pt == 10


def test_explanations_are_bullets_one_per_sentence(draft, tmp_path):
    out, _ = build_docx(draft, tmp_path / "bl.docx", fhx_name="x.fhx", mode="endnote")
    d = Document(str(out))
    bullets = [p for p in d.paragraphs if p.style.name == "List Bullet"]
    assert len(bullets) == sum(len(s.sentences) for s in draft.sections) and all(len(b.text) < 400 for b in bullets)
