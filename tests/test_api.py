import json
import time

import pytest
from fastapi.testclient import TestClient

import src.api.routes as appmod
from src.api.routes import create_app
from src.schemas import ReviewFlag, SpecDraft


@pytest.fixture
def mock_client(monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_MODE", "true")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(appmod, "MOCK_STAGE_SECONDS", 0.02)
    return TestClient(create_app(tmp_path / "data"))


def wait_done(c, job_id):
    for _ in range(100):
        s = c.get(f"/jobs/{job_id}").json()
        if s["status"] == "done":
            return s
        time.sleep(0.02)
    raise AssertionError(s)


def test_mock_mode_serves_every_endpoint_without_a_model(mock_client):
    c = mock_client
    assert c.get("/health").json() == {"ok": True, "mock_mode": True}
    r = c.post("/jobs", json={"fhx_file": "x.fhx", "module_class": "_EM-DEMO-CL"})
    assert r.status_code == 202
    jid = r.json()["job_id"]
    first = c.get(f"/jobs/{jid}").json()
    assert first["status"] in ("running", "done") and first["stages"] == ["chunk", "extract", "verify", "generate", "review", "assemble"]
    assert c.get(f"/jobs/{jid}/draft").status_code in (200, 409)
    done = wait_done(c, jid)
    assert done["progress"] == 1.0 and done["stage"] is None
    draft = SpecDraft.model_validate(c.get(f"/jobs/{jid}/draft").json())
    assert [s.number for s in draft.sections] == ["6.1.5", "6.1.6", "6.1.7"]
    flags = [ReviewFlag.model_validate(f) for f in c.get(f"/jobs/{jid}/flags").json()]
    assert flags and flags[0].question
    d = c.get(f"/jobs/{jid}/docx")
    assert d.status_code == 200 and d.content[:2] == b"PK" and "wordprocessingml" in d.headers["content-type"]
    assert c.get("/modules").json()[0]["module_class"] == "_EM-DEMO-CL"


def test_mock_progress_moves_through_the_stages_and_streams(mock_client, monkeypatch):
    monkeypatch.setattr(appmod, "MOCK_STAGE_SECONDS", 0.05)
    monkeypatch.setattr(appmod, "SSE_POLL_SECONDS", 0.005)
    c = mock_client
    jid = c.post("/jobs", json={"fhx_file": "x.fhx", "module_class": "m"}).json()["job_id"]
    with c.stream("GET", f"/jobs/{jid}/events") as r:
        events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
    stages = [e["stage"] for e in events if e["status"] == "running"]
    assert stages[0] == "chunk" and "assemble" in stages and stages == sorted(stages, key=appmod.STAGES.index)
    assert events[-1]["status"] == "done"


def test_unknown_job_is_404_and_draft_before_done_is_409(mock_client, monkeypatch):
    monkeypatch.setattr(appmod, "MOCK_STAGE_SECONDS", 10)
    c = mock_client
    assert c.get("/jobs/nope").status_code == 404
    jid = c.post("/jobs", json={"fhx_file": "x.fhx", "module_class": "m"}).json()["job_id"]
    assert c.get(f"/jobs/{jid}/draft").status_code == 409


def test_real_mode_rejects_paths_outside_input_and_needs_a_key_only_for_model_switches(monkeypatch, tmp_path):
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.delenv("GENAI_API_KEY", raising=False)
    monkeypatch.setenv("GENAI_MODEL_EXTRACT_ENABLED", "1")   # a model reads the file, so a key is needed (code-only mode needs none)
    (tmp_path / "data" / "input").mkdir(parents=True)
    (tmp_path / "data" / "input" / "ok.fhx").write_text("x")
    (tmp_path / "secret.txt").write_text("s")
    c = TestClient(create_app(tmp_path / "data"))
    assert c.post("/jobs", json={"fhx_file": "../../secret.txt", "module_class": "m"}).status_code == 400
    assert c.post("/jobs", json={"fhx_file": "missing.fhx", "module_class": "m"}).status_code == 400
    r = c.post("/jobs", json={"fhx_file": "ok.fhx", "module_class": "m"})
    assert r.status_code == 503 and "GENAI_API_KEY" in r.json()["detail"]
    assert c.get("/modules").json() == []


def test_openapi_documents_every_endpoint():
    paths = create_app().openapi()["paths"]
    for p in ("/jobs", "/jobs/{job_id}", "/jobs/{job_id}/draft", "/jobs/{job_id}/flags", "/jobs/{job_id}/docx", "/modules"):
        assert p in paths
