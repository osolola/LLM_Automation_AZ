import dataclasses
import json
import shutil

import pytest
from conftest import FHX, needs_fhx
from fakeall import router
from fakellm import SETTINGS

from src.pipeline import STAGES, PipelineError, run_pipeline

pytestmark = needs_fhx
CLASS = "_EM-CIPDRN-CL"


def setup(tmp_path):
    shutil.copy(FHX, tmp_path / FHX.name)
    return tmp_path / "data"


def test_fhx_to_docx_end_to_end(tmp_path, chunk_dir):
    data, seen = setup(tmp_path), []
    out = run_pipeline(tmp_path / FHX.name, CLASS, data, SETTINGS, router(chunk_dir), progress=lambda s, f: seen.append(s))
    assert out.exists() and out.suffix == ".docx"
    assert [s for s in seen if s != "done"] == STAGES and seen[-1] == "done"
    assert json.loads((data / "extracted" / f"{CLASS}.verify.json").read_text())["passed"] is True
    reviewed = json.loads((data / "generated" / f"{CLASS}.reviewed.json").read_text())
    assert "DUP-CLOSED-CIP" in {f["id"] for f in reviewed["flags"]}
    assert "DRAFT" in reviewed["status"]


def test_code_only_mode_needs_no_model(tmp_path):
    data = setup(tmp_path)
    plain = dataclasses.replace(SETTINGS, model_review_enabled=False, model_extract_enabled=False)
    out = run_pipeline(tmp_path / FHX.name, CLASS, data, plain)     # no client at all
    assert out.exists()
    v = json.loads((data / "extracted" / f"{CLASS}.verify.json").read_text())
    assert v["passed"] is True and v["reader"] == "code" and v["model_cross_check"] is None


def test_the_model_reads_and_code_checks_it(tmp_path, chunk_dir):
    data = setup(tmp_path)
    run_pipeline(tmp_path / FHX.name, CLASS, data, SETTINGS, router(chunk_dir))
    v = json.loads((data / "extracted" / f"{CLASS}.verify.json").read_text())
    assert v["passed"] and v["reader"] == "model" and v["model_cross_check"]["agrees"] is True
    assert (data / "extracted" / f"{CLASS}.code.json").exists()     # the independent code reading it was checked against
    assert json.loads((data / "extracted" / f"{CLASS}.json").read_text())["alarms"]


def test_a_model_that_disagrees_with_the_code_stops_the_run(tmp_path, chunk_dir):
    def drop_an_alarm(payload):          # an omission cannot be snapped back, so verification must fail
        payload["alarms"].pop()
        return payload

    data = setup(tmp_path)
    with pytest.raises(PipelineError) as e:
        run_pipeline(tmp_path / FHX.name, CLASS, data, SETTINGS, router(chunk_dir, tamper={"alarms": drop_an_alarm}))
    assert e.value.stage == "verify" and e.value.details
    assert not (data / "generated").exists() or not list((data / "generated").glob("*.json"))   # nothing unverified is explained or shipped
    assert not (data / "output" / f"DDS_Section6_{CLASS}.docx").exists()


def test_a_model_that_answers_wrongly_is_stopped_by_verification(tmp_path, chunk_dir):
    data = setup(tmp_path)
    bad = dataclasses.replace(SETTINGS, model_extract="bad-extract")   # the fake gives plausible but wrong answers for models named bad-*
    with pytest.raises(PipelineError) as e:
        run_pipeline(tmp_path / FHX.name, CLASS, data, bad, router(chunk_dir))
    assert e.value.stage == "verify" and e.value.details
    assert not (data / "output" / f"DDS_Section6_{CLASS}.docx").exists()


def test_a_file_that_cannot_be_chunked_fails_at_the_chunk_stage(tmp_path):
    bad = tmp_path / "x.fhx"
    bad.write_text("not an fhx", encoding="utf-8")
    with pytest.raises(PipelineError) as e:
        run_pipeline(bad, "NOPE", tmp_path / "data", SETTINGS)
    assert e.value.stage == "chunk" and e.value.exit_code == 2
