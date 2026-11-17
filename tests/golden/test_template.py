"""The explanation is written by code: identical every run, grounded in the data, no model involved."""

import dataclasses
from pathlib import Path

import httpx
import pytest
from conftest import ROOT, needs_fhx
from fakellm import SETTINGS

from src.generate.template import template_draft
from src.llm.client import LLMClient
from src.review.runner import review_draft
from src.verify.oracle import build_oracle
from src.verify.prose import verify_prose

pytestmark = needs_fhx
ALL = ["_EM-CIPDRN-CL", "_EM-TANK-ILD-CL", "_EM-SPLY-ILD-CL", "_EM-MIXER-ILD-CL"]


@pytest.fixture(scope="module")
def module(chunk_dir):
    return build_oracle(chunk_dir)


def dump(d):
    return [(s.number, [(x.text, x.paragraph, [p.block_path for p in x.provenance]) for x in s.sentences]) for s in d.sections]


def test_same_data_gives_identical_text_every_time(module):
    assert dump(template_draft(module)) == dump(template_draft(module))


def test_every_bullet_is_grounded_in_the_data_and_sourced(module):
    d = template_draft(module)
    for sec in d.sections:
        assert verify_prose(sec, module).passed and all(s.provenance for s in sec.sentences)
    assert d.flags == [] and d.model_versions == {"explanation": "code templates (no model)"}


def test_cip_wording_and_order(module):
    d = template_draft(module)
    t5 = [s.text for s in d.sections[0].sentences]
    assert t5[:3] == ["HOLD is selected with command value 0.", "HOLD is enabled by default.", "Step S0000 (Start) is the initial step."]
    assert "Writes FALSE to '^/MONITOR/HM_02.CV' through '^/MONITOR/HM_16.CV'." in t5
    assert 'Action A0010 (Set Message: Hold State) shows the operator message "Hold State" with type \'_MSG_TYPE:INFO\'.' in t5
    t6 = [s.text for s in d.sections[1].sentences]
    assert t6[1].startswith("Check 1: if (SM_HEALTHY = FALSE), FAIL is set to '_EM_FAILURES:Device Failure'")
    assert "Check 6 is only reached when" in t6[-14] or any("Check 6 is only reached" in x for x in t6)
    assert [s.paragraph for s in d.sections[0].sentences if s.text.endswith("is selected with command value 2.")] == [2]


def test_all_four_classes_are_covered_and_stable():
    for c in ALL:
        dirs = ROOT / "data" / "chunks" / c
        if not (dirs / "index.json").exists():
            pytest.skip(f"{c} not chunked")
        m = build_oracle(dirs)
        d = template_draft(m)
        assert dump(d) == dump(template_draft(m))
        assert all(verify_prose(s, m).passed for s in d.sections), c
        assert sum(1 for s in d.sections[1].sentences if s.text.startswith("Check ")) >= 6


def test_model_review_is_off_by_default_so_no_model_is_called(module):
    called = []

    def h(req):
        called.append(1)
        return httpx.Response(500)

    c = LLMClient(SETTINGS, log_dir=Path("/tmp/dds_unused"), transport=httpx.MockTransport(h), backoff_s=0)
    off = dataclasses.replace(SETTINGS, model_review_enabled=False)
    out = review_draft(template_draft(module), module, c, off)
    assert called == [] and "review" not in out.model_versions
    assert {"DUP-CLOSED-CIP", "SLOTS-UNUSED"} <= {f.id for f in out.flags}
    assert not any(f.source == "model" for f in out.flags)
