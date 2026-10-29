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


def test_a_failing_verification_stops_the_pipeline_before_generation(tmp_path, chunk_dir):
    def drop_an_alarm(payload):          # an omission cannot be snapped back, so verification must fail
        payload["alarms"].pop()
        return payload

    data = setup(tmp_path)
    with pytest.raises(PipelineError) as e:
        run_pipeline(tmp_path / FHX.name, CLASS, data, SETTINGS, router(chunk_dir, tamper={"alarms": drop_an_alarm}))
    assert e.value.stage == "verify"
    assert not (data / "generated").exists() or not list((data / "generated").glob("*.json"))
    assert not (data / "output" / f"DDS_Section6_{CLASS}.docx").exists()
