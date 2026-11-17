"""Any uploaded document can be asked about: no report for it, but the chat reads it and cites where each answer came from."""

import json
import re
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api.routes import create_app
from src.chat.answer import answer_question, write_facts
from src.chat.documents import UnreadableDocument, build_document_facts
from src.chat.index import Ranker
from src.config import Settings
from src.llm.client import LLMClient

SETTINGS = Settings(base_url="https://genai.rcac.purdue.edu", api_key="test-key", model_generate="fake-chat", model_chat="fake-chat", model_extract_enabled=False)
NOTES = "\n".join(f"Line {i}: filler about nothing in particular" for i in range(1, 60)) + "\nThe agitator stop level is 12.5 percent and must not be changed.\n" + "\n".join(f"Tail {i}" for i in range(30))
CONTROL_MODULE = 'MODULE_CLASS NAME="_V-CL" CATEGORY="Library/Control Module Classes/X"\n{\n  DESCRIPTION="valve"\n  ATTRIBUTE NAME="OUT" TYPE=FLOAT\n  {\n  }\n}\n'


def reply_citing(match: str):
    """A scripted model: answers with the first fact whose text contains ``match``, cited."""
    def handler(req: httpx.Request) -> httpx.Response:
        prompt = json.loads(req.content)["messages"][-1]["content"]
        facts = {m.group(1): m.group(2) for m in re.finditer(r"^\[(F\d+)\] (.*?)(?=\n\n\[F|\n\nQuestion:|\Z)", prompt, re.DOTALL | re.MULTILINE)}   # passages span lines
        fid = next((i for i, t in facts.items() if match in t), None)
        text = f"{match} [{fid}]." if fid else "That is not in the file."
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    return lambda settings=SETTINGS: LLMClient(settings, log_dir=Path(tempfile.mkdtemp()) / "calls", transport=httpx.MockTransport(handler), backoff_s=0, cache=False)


def make_docx(path: Path) -> None:
    from docx import Document

    d = Document()
    d.add_paragraph("Maintenance procedure")
    d.add_paragraph("Replace the rupture disk every 12 months.")
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Item", "Interval"
    t.rows[1].cells[0].text, t.rows[1].cells[1].text = "Vent filter", "6 months"
    d.save(str(path))


def make_pdf(path: Path) -> None:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 700, "Page one is an introduction.")
    c.showPage()
    c.drawString(72, 700, "The transfer line is cleaned with caustic at 70 degrees.")
    c.showPage()
    c.save()


def test_text_passages_remember_their_lines(tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text(NOTES)
    facts = build_document_facts(p)
    hit = Ranker(facts).top("what is the agitator stop level")[0]
    assert "12.5 percent" in hit.text and hit.kind == "document" and hit.section == "lines"
    assert hit.start_line <= 60 <= hit.end_line


def test_word_documents_include_tables(tmp_path):
    p = tmp_path / "proc.docx"
    make_docx(p)
    top = Ranker(build_document_facts(p)).top("how often is the vent filter replaced")
    assert any("Vent filter | 6 months" in f.text for f in top)


def test_pdf_passages_are_cited_by_page(tmp_path):
    p = tmp_path / "manual.pdf"
    make_pdf(p)
    hit = Ranker(build_document_facts(p)).top("what is the transfer line cleaned with")[0]
    assert "caustic" in hit.text and hit.section == "page 2" and (hit.start_line, hit.end_line) == (2, 2)


def test_an_fhx_of_another_kind_is_summarised_block_by_block_and_searchable(tmp_path):
    p = tmp_path / "valve.fhx"
    p.write_bytes(("﻿" + CONTROL_MODULE).encode("utf-16-le"))
    facts = build_document_facts(p)
    assert any("MODULE_CLASS _V-CL" in f.text and "1 parameters declared" in f.text and f.section == "block summary" for f in facts)
    assert any("DESCRIPTION=\"valve\"" in f.text for f in facts)


def test_unreadable_files_are_refused_plainly(tmp_path):
    with pytest.raises(UnreadableDocument):
        build_document_facts(tmp_path / "a.exe")
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a word file")
    with pytest.raises(UnreadableDocument):
        build_document_facts(bad)
    empty = tmp_path / "empty.txt"
    empty.write_text("   \n  ")
    with pytest.raises(UnreadableDocument):
        build_document_facts(empty)


def test_answers_about_a_document_cite_the_place_not_fhx_lines(tmp_path):
    p = tmp_path / "manual.pdf"
    make_pdf(p)
    data = tmp_path / "data"
    write_facts(build_document_facts(p, "manual.pdf"), data / "generated" / "doc_manual.facts.json")
    a = answer_question("doc_manual", "what is the transfer line cleaned with", [], data, reply_citing("caustic at 70 degrees")(), SETTINGS)
    assert a.grounded and a.citations[0].section == "page 2"
    assert "Sources: F" in a.answer and "manual.pdf, page 2 2" in a.answer and "FHX" not in a.answer


@pytest.mark.parametrize("name, writer, question, match", [
    ("notes.txt", lambda p: p.write_text(NOTES), "what is the agitator stop level", "12.5 percent"),
    ("proc.docx", make_docx, "when is the rupture disk replaced", "rupture disk every 12 months"),
    ("manual.pdf", make_pdf, "what is the transfer line cleaned with", "caustic at 70 degrees"),
])
def test_upload_any_document_then_ask(tmp_path, monkeypatch, name, writer, question, match):
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_API_KEY", "test-key")
    monkeypatch.setenv("GENAI_MODEL_CHAT", "fake-chat")
    src = tmp_path / name
    writer(src)
    c = TestClient(create_app(tmp_path / "data", client_factory=reply_citing(match)))
    r = c.post(f"/upload?filename={name}", content=src.read_bytes())
    assert r.status_code == 202, r.text
    jid = r.json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] == "done", s
    assert s["summary"]["kind"] == "document" and s["summary"]["passages"] >= 1
    assert c.get(f"/jobs/{jid}/pdf").status_code == 404                   # no report for a plain document
    a = c.post(f"/jobs/{jid}/chat", json={"question": question})
    assert a.status_code == 200 and a.json()["grounded"] and a.json()["citations"][0]["kind"] == "document", a.text


def test_an_unsupported_fhx_and_odd_uploads_behave(tmp_path, monkeypatch):
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_API_KEY", "test-key")
    monkeypatch.setenv("GENAI_MODEL_CHAT", "fake-chat")
    c = TestClient(create_app(tmp_path / "data", client_factory=reply_citing("valve")))
    assert c.post("/upload?filename=x.exe", content=b"MZ").status_code == 415
    assert c.post("/upload?filename=x.txt", content=b"").status_code == 400
    r = c.post("/upload?filename=valve.fhx", content=("﻿" + CONTROL_MODULE).encode("utf-16-le"))       # a control module class: no report, still a chat
    assert r.status_code == 202
    jid = r.json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] == "done" and s["summary"]["kind"] == "document"
    assert c.post(f"/jobs/{jid}/chat", json={"question": "what is this"}).status_code == 200
    r = c.post("/upload?filename=broken.docx", content=b"not a word file")
    jid = r.json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] == "failed" and "Word" in s["error"]


def test_the_page_has_no_file_dropdown():
    page = Path("src/api/static/index.html").read_text(encoding="utf-8")
    assert "chatmod" not in page and "<select" not in page and "/modules/" not in page
    assert "/jobs/${encodeURIComponent(chatJob)}/chat" in page
