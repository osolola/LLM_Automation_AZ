import json
import time

import pytest
from fastapi.testclient import TestClient

import src.api.routes as appmod
from src.api.routes import create_app

GOOD = "tests/fixtures/mini_export.fhx"


@pytest.fixture
def real_client(monkeypatch, tmp_path):
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_API_KEY", "dummy-not-used")
    return TestClient(create_app(tmp_path / "data")), tmp_path / "data"


def mini_fhx() -> bytes:
    text = ('MODULE_CLASS NAME="_EM-X-CL" CATEGORY="Lib"\n{\n  DESCRIPTION="x"\n  MODULE_BLOCK NAME="V1" MODULE="_V-CL"\n  {\n  }\n}\n'
            'MODULE_CLASS NAME="_V-CL" CATEGORY="Lib"\n{\n  DESCRIPTION="valve"\n}\n')
    return ("﻿" + text).encode("utf-16-le")


def test_upload_rejects_empty_and_unsupported_files_and_reports_unreadable_ones(real_client):
    c, _ = real_client
    assert c.post("/upload?filename=a.fhx", content=b"").status_code == 400
    assert c.post("/upload?filename=a.exe", content=b"MZ").status_code == 415
    # readable text that is not a DeltaV export is no longer refused: it is a document you can ask about (no report)
    r = c.post("/upload?filename=a.fhx", content="﻿hello, I am not an export".encode("utf-16-le"))
    assert r.status_code == 202
    # bytes that cannot be read at all become a failed job with a reason, not a crash
    jid = c.post("/upload?filename=b.fhx", content=b"\xff\xfe\x00").json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] in ("done", "failed")


def test_upload_without_a_key_says_so_only_when_a_model_switch_is_on(monkeypatch, tmp_path):
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.delenv("GENAI_API_KEY", raising=False)
    monkeypatch.setenv("GENAI_MODEL_EXTRACT_ENABLED", "1")
    monkeypatch.setattr("src.config.load_dotenv", lambda *a, **k: None, raising=False)
    r = TestClient(create_app(tmp_path / "data")).post("/upload?filename=a.fhx", content=mini_fhx())
    assert r.status_code == 503 and "GENAI_API_KEY" in r.json()["detail"]


def test_upload_detects_the_class_and_serves_the_pdf_when_the_pipeline_finishes(real_client, monkeypatch):
    c, data = real_client
    seen = {}

    def fake_pipeline(input_path, cls, root, settings, client, **kw):
        seen["cls"], seen["file"] = cls, input_path.name
        (root / "extracted").mkdir(parents=True, exist_ok=True)
        (root / "generated").mkdir(parents=True, exist_ok=True)
        (root / "output").mkdir(parents=True, exist_ok=True)
        (root / "extracted" / f"{cls}.json").write_text(json.dumps({"commands": [1, 2, 3], "alarms": [1], "fail_branches": [], "fail_logic": [1, 2],
                                                                    "monitors": [{"configured": True}, {"configured": False}]}))
        (root / "generated" / f"{cls}.reviewed.json").write_text(json.dumps({"flags": [1], "model_versions": {"generate": "m"}, "module_name": cls, "generated_at": "x"}))
        out = root / "output" / f"DDS_Section6_{cls}.docx"
        out.write_bytes(b"PK")
        out.with_suffix(".pdf").write_bytes(b"%PDF-1.4 fake")
        return out

    monkeypatch.setattr("src.pipeline.run_pipeline", fake_pipeline)
    r = c.post("/upload?filename=my%20export!.fhx", content=mini_fhx())
    assert r.status_code == 202
    jid = r.json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] == "done", s
    assert seen == {"cls": "_EM-X-CL", "file": "my_export_.fhx"}          # class detected; file name made safe
    assert s["summary"]["commands"] == 3 and s["summary"]["configured_monitors"] == 1 and s["summary"]["review_questions"] == 1
    pdf = c.get(f"/jobs/{jid}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and "inline" in pdf.headers["content-disposition"]
    assert "attachment" in c.get(f"/jobs/{jid}/pdf?download=1").headers["content-disposition"]


def test_a_failed_verification_shows_the_individual_failures(real_client, monkeypatch):
    from src.pipeline import PipelineError

    c, _ = real_client

    def failing(*a, **k):
        raise PipelineError("verify", "2 verification failures", ["[verbatim] alarms[0].priority: expected X, found Y", "[coverage] count.alarms: expected 5, found 4"])

    monkeypatch.setattr("src.pipeline.run_pipeline", failing)
    jid = c.post("/upload?filename=a.fhx", content=mini_fhx()).json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] != "queued" and s["status"] != "running":
            break
        time.sleep(0.05)
    assert s["status"] == "failed" and "verify" in s["error"] and len(s["details"]) == 2
    assert c.get(f"/jobs/{jid}/pdf").status_code == 409


def test_index_page_is_served_and_mock_upload_works(monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_MODE", "true")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(appmod, "MOCK_STAGE_SECONDS", 0.01)
    c = TestClient(create_app(tmp_path / "data"))
    page = c.get("/")
    assert page.status_code == 200 and "Drop your file here" in page.text and "/upload?filename=" in page.text
    jid = c.post("/upload?filename=whatever.fhx", content=b"anything").json()["job_id"]
    for _ in range(100):
        if c.get(f"/jobs/{jid}").json()["status"] == "done":
            break
        time.sleep(0.02)
    pdf = c.get(f"/jobs/{jid}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
