import json

import httpx
import pytest
from conftest import needs_fhx
from fakegen import FakeWriter
from fakellm import SETTINGS

from src.generate.runner import generate_draft
from src.llm.client import LLMClient
from src.review.deterministic import module_flags
from src.review.runner import ReviewerFamilyError, check_families, model_family, review_draft
from src.verify.oracle import build_oracle

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def module(chunk_dir):
    return build_oracle(chunk_dir)


@pytest.fixture(scope="module")
def draft(module, tmp_path_factory):
    return generate_draft(module, FakeWriter(module).client(tmp_path_factory.mktemp("g")), SETTINGS)


def reviewer(tmp_path, reply):
    def h(req):
        body = reply(json.loads(req.content)["messages"][-1]["content"]) if callable(reply) else reply
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}], "usage": {}})

    return LLMClient(SETTINGS, log_dir=tmp_path, transport=httpx.MockTransport(h), backoff_s=0)


def test_duplicate_action_flag_is_deterministic_and_cites_both_commands(module):
    flags = {f.id: f for f in module_flags(module)}
    f = flags["DUP-CLOSED-CIP"]
    paths = {p.block_path for p in f.provenance}
    assert {"COMMAND_00001/S0010/A0020", "COMMAND_00002/S0010/A0020"} <= paths
    assert f.category == "duplicate_actions" and f.source == "code"
    assert "operator message text" in f.detail
    assert "confirm whether this is intended" in f.question


def test_other_deterministic_flags(module):
    ids = {f.id for f in module_flags(module)}
    assert {"SLOTS-UNUSED", "EMPTY-PRIMARY_CONTROL_DISPLAY", "UNREF-HOLD"} <= ids
    assert "30 of" not in " ".join(f.summary for f in module_flags(module))


def test_review_always_includes_the_duplicate_flag_even_if_the_model_finds_nothing(module, draft, tmp_path):
    out = review_draft(draft, module, reviewer(tmp_path, {"flags": []}), SETTINGS)
    assert "DUP-CLOSED-CIP" in {f.id for f in out.flags}
    assert out.model_versions["review"] == "fake-review"
    assert out.flags[0].source == "code"


def test_model_flags_are_merged_after_the_code_flags(module, draft, tmp_path):
    reply = {"flags": [{"category": "question", "summary": "Is HM_01 tied to the right condition?", "detail": "d",
                        "question": "Confirm HM_01.", "provenance": ["MONITOR/HM_01"]}]}
    out = review_draft(draft, module, reviewer(tmp_path, reply), SETTINGS)
    assert out.flags[-1].id == "REV-1" and out.flags[-1].source == "model"


def test_flag_asserting_a_defect_is_rejected_and_retried(module, draft, tmp_path):
    seen = []

    def reply(prompt):
        seen.append(prompt)
        return {"flags": [{"category": "question", "summary": "CIP is wrong", "detail": "d", "question": "q?", "provenance": ["COMMAND_00002"]}]}

    out = review_draft(draft, module, reviewer(tmp_path, reply), SETTINGS)
    assert len(seen) == 3 and "wrong" in seen[1]
    assert "REV-UNAVAILABLE" in {f.id for f in out.flags}


def test_planted_errors_are_caught_by_code_alone(module, draft, tmp_path):
    d = json.loads(draft.model_dump_json())
    s5, s6 = d["sections"][0], d["sections"][1]
    # 1. change one value in a sentence
    s5["sentences"][1]["text"] = s5["sentences"][1]["text"] + " The delay is 97 seconds."
    # 2. swap two fail-logic branch sentences
    idx = next(i for i, s in enumerate(s6["sentences"]) if any(p["block_path"].endswith("/BRANCH_2") for p in s["provenance"]))
    idx0 = next(i for i, s in enumerate(s6["sentences"]) if any(p["block_path"].endswith("/BRANCH_1") for p in s["provenance"]))
    s6["sentences"][idx], s6["sentences"][idx0] = s6["sentences"][idx0], s6["sentences"][idx]
    from src.schemas import SpecDraft
    out = review_draft(SpecDraft.model_validate(d), module, reviewer(tmp_path, {"flags": []}), SETTINGS)
    ids = {f.id for f in out.flags}
    assert any(i.startswith("PROSE-6.1.5") for i in ids), ids      # changed value
    assert "ORDER-6.1.6" in ids, ids                               # swapped branches
    clean = review_draft(draft, module, reviewer(tmp_path, {"flags": []}), SETTINGS)
    assert not any(f.id.startswith(("PROSE-", "ORDER-")) for f in clean.flags)


def test_reviewer_must_be_a_different_family():
    assert model_family("gpt-oss:120b") == "openai-oss" and model_family("qwq:32b-fp16") == "qwen"
    with pytest.raises(ReviewerFamilyError), pytest.warns(UserWarning):
        check_families("gpt-oss:120b", "gpt-oss:20b")
    with pytest.warns(UserWarning):
        check_families("gpt-oss:120b", "gpt-oss:20b", allow_same=True)
    check_families("gpt-oss:120b", "phi4:latest")


def test_a_summary_sentence_citing_every_branch_up_front_is_not_flagged_as_misordered(module, draft, tmp_path):
    """Regression: a live run cited BRANCH_1..6 in the first sentence, then each branch again, and was wrongly flagged."""
    from src.schemas import Provenance, Sentence, SpecDraft
    d = json.loads(draft.model_dump_json())
    s6 = d["sections"][1]
    cite_all = Sentence(text="The checks run in order and evaluation stops at the first matching condition.",
                        provenance=[Provenance(block_path=f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}") for i in range(1, 7)])
    s6["sentences"].insert(0, json.loads(cite_all.model_dump_json()))
    out = review_draft(SpecDraft.model_validate(d), module, reviewer(tmp_path, {"flags": []}), SETTINGS)
    assert "ORDER-6.1.6" not in {f.id for f in out.flags}
