"""Files the pipeline cannot document must fail with a clear message, never a traceback."""

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from src.api.routes import create_app
from src.cli import app
from src.config import Settings
from src.ingest.chunk import run_chunker
from src.ingest.detect import detect
from src.ingest.inspect import inspect_fhx
from src.ingest.splitter import ChunkerError
from src.pipeline import PipelineError, run_pipeline

CONTROL_MODULE = 'MODULE_CLASS NAME="_V-CL" CATEGORY="Library/Control Module Classes/X"\n{\n  DESCRIPTION="valve"\n}\n'
ONLY_FBD = 'FUNCTION_BLOCK_DEFINITION NAME="C_X" CATEGORY=""\n{\n  DESCRIPTION="composite"\n}\n'
EM = ('MODULE_CLASS NAME="_EM-X-CL" CATEGORY="Library/Equipment Module Classes/X"\n{\n  DESCRIPTION="x"\n  MODULE_BLOCK NAME="V1" MODULE="_V-CL"\n  {\n  }\n}\n'
      + CONTROL_MODULE)
SETTINGS = Settings(base_url="https://genai.rcac.purdue.edu", model_extract_enabled=False)


def write(tmp_path, text, name="x.fhx"):
    p = tmp_path / name
    p.write_bytes(("﻿" + text).encode("utf-16-le"))
    return p


@pytest.mark.parametrize("text, kind, why", [
    (CONTROL_MODULE, None, "control module class"),
    (ONLY_FBD, None, "no equipment module class or phase class"),
    (EM, "em", ""),
])
def test_detect_says_what_a_file_is(tmp_path, text, kind, why):
    d = detect(write(tmp_path, text))
    assert d.kind == kind and why in d.reason


def test_a_class_that_is_not_in_the_file_fails_at_the_chunk_stage_with_exit_code_2(tmp_path, monkeypatch):
    monkeypatch.setenv("GENAI_MODEL_EXTRACT_ENABLED", "0")
    p = write(tmp_path, CONTROL_MODULE)
    with pytest.raises(ChunkerError):
        run_chunker(p, "NOPE", tmp_path / "chunks")
    with pytest.raises(PipelineError) as e:
        run_pipeline(p, "NOPE", tmp_path / "data", SETTINGS)
    assert e.value.stage == "chunk" and e.value.exit_code == 2
    r = CliRunner().invoke(app, ["run", "--input", str(p), "--class", "NOPE", "--data", str(tmp_path / "d")])
    assert r.exit_code == 2 and "Traceback" not in r.output and "not found" in r.output


def test_inspect_lists_blocks_and_gives_a_verdict_without_failing(tmp_path):
    p = write(tmp_path, CONTROL_MODULE)
    ins = inspect_fhx(p)
    assert ins.kind is None and "control module class" in ins.verdict() and ins.blocks[0].keyword == "MODULE_CLASS"
    r = CliRunner().invoke(app, ["inspect", "--input", str(p)])
    assert r.exit_code == 0 and "Verdict: unsupported" in r.output


def test_upload_of_an_unsupported_fhx_becomes_a_document_you_can_ask_about(monkeypatch, tmp_path):
    """No report for a control module class, but no dead end either: it is searchable, and inspect still says what it is."""
    import time

    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_MODEL_EXTRACT_ENABLED", "0")
    c = TestClient(create_app(tmp_path / "data"))
    r = c.post("/upload?filename=cm.fhx", content=("﻿" + CONTROL_MODULE).encode("utf-16-le"))
    assert r.status_code == 202
    jid = r.json()["job_id"]
    for _ in range(100):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert s["status"] == "done" and s["summary"]["kind"] == "document"
    assert c.get(f"/jobs/{jid}/pdf").status_code == 404
    ins = c.get("/inspect/cm.fhx").json()
    assert ins["kind"] is None and "control module class" in ins["reason"] and ins["blocks"][0]["keyword"] == "MODULE_CLASS"
