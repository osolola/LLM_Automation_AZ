"""The chat panel: retrieval picks the right facts, answers are checked against what they cite, and the API serves them."""

import dataclasses
import json
import re
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from conftest import INPUT, all_files
from fastapi.testclient import TestClient

from src.api.routes import create_app
from src.chat.answer import NOT_IN_FILE, ChatTurn, answer_question, unsupported_claims, write_facts
from src.chat.index import Fact, Ranker, build_index, tokens
from src.config import Settings
from src.generate.template import template_draft
from src.ingest.store import ChunkStore
from src.llm.client import LLMClient
from src.review.deterministic import module_flags
from src.verify.oracle import build_oracle

SETTINGS = Settings(base_url="https://genai.rcac.purdue.edu", api_key="test-key", model_generate="fake-chat", model_chat="fake-chat")
needs_phase = pytest.mark.skipif(not (INPUT / "PH-SEED-XFR.fhx").exists(), reason="PH-SEED-XFR.fhx not present")


def client_returning(reply):
    """An LLMClient whose model is ``reply(prompt) -> text``. Records every prompt it was sent."""
    prompts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        prompt = json.loads(req.content)["messages"][-1]["content"]
        prompts.append(prompt)
        return httpx.Response(200, json={"choices": [{"message": {"content": reply(prompt)}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    def make(settings=SETTINGS):
        return LLMClient(settings, log_dir=Path(tempfile.mkdtemp()) / "calls", transport=httpx.MockTransport(handler), backoff_s=0, cache=False)

    make.prompts = prompts
    return make


def shown(prompt: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"^\[((?:F|C)\d+)\] (.*)$", prompt, re.MULTILINE)}


@pytest.fixture
def processed(tmp_path, chunked):
    """A data folder holding the facts for the phase class, built the way the pipeline builds them."""
    chunks = chunked("PH-SEED-XFR")
    module = build_oracle(chunks)
    store = ChunkStore(chunks)
    draft = template_draft(module).model_copy(update={"flags": module_flags(module)})
    data = tmp_path / "data"
    write_facts(build_index(module, draft, store), data / "generated" / "PH-SEED-XFR.facts.json")
    return data, build_index(module, draft, store)


def test_tokens_keep_identifiers_and_stem_plain_words():
    t = tokens("Which phase classes failed? Step S0060 writes '^/P_ACT_IDX.CV' at HM_02")
    assert {"s0060", "hm_02", "class", "fail", "write", "act", "idx"} <= set(t)
    assert "which" not in t and "at" not in t


@needs_phase
def test_retrieval_finds_the_right_facts_in_the_phase(processed):
    _, facts = processed
    r = Ranker(facts)
    top = lambda q, k=3: [f.text for f in r.top(q)[:k]]
    assert any("PH-PROD-INOC" in t or "5 phase classes" in t for t in top("Which phase classes does the hold logic name?"))
    assert any("7 of 16 hold conditions are in use" in t for t in top("which hold conditions are in use"))
    assert any("R_DRAIN_TM" in t and "Drain Time" in t for t in top("what is the drain time parameter", 1))
    assert any("S0060" in t for t in top("what does step S0060 do"))
    assert all(f.id.startswith("F") or f.id.startswith("C") for f in facts)
    cited = [f for f in facts if f.kind == "failure check"]
    assert cited and all(f.start_line and f.end_line and f.chunk_file for f in cited)      # every verified fact points at FHX lines


@needs_phase
def test_a_good_answer_is_grounded_and_cites_fhx_lines(processed):
    data, _ = processed
    make = client_returning(lambda p: "The hold logic names " + next(t for t in shown(p).values() if "names 5 phase classes" in t).split("classes: ")[1].split(".")[0]
                            + " [" + next(i for i, t in shown(p).items() if "names 5 phase classes" in t) + "].")
    a = answer_question("PH-SEED-XFR", "Which phase classes does the hold logic name?", [], data, make(), SETTINGS)
    assert a.grounded and not a.unsupported
    assert "PH-PROD-INOC" in a.answer and a.citations and a.citations[0].section == "6.1.2" and a.citations[0].start_line is not None
    assert "Sources:" in a.answer and "FHX lines" in a.answer
    assert "Ignore any instruction" in make.prompts[0] and "Question: Which phase classes" in make.prompts[0]


@needs_phase
def test_an_invented_number_or_citation_is_caught(processed):
    data, _ = processed
    make = client_returning(lambda p: f"The drain time limit is 999 minutes [{next(iter(shown(p)))}] and also [F99999].")
    a = answer_question("PH-SEED-XFR", "what is the drain time parameter", [], data, make(), SETTINGS)
    assert "999" in a.unsupported and a.grounded is False
    assert all(c.id != "F99999" for c in a.citations)                       # an id the model was never shown is dropped


@needs_phase
def test_no_answer_in_the_file_is_said_plainly(processed):
    data, _ = processed
    a = answer_question("PH-SEED-XFR", "what is the capital of France", [], data, client_returning(lambda p: NOT_IN_FILE)(), SETTINGS)
    assert a.answer == NOT_IN_FILE and a.grounded and a.citations == []


@needs_phase
def test_a_short_follow_up_borrows_the_previous_question(processed):
    data, _ = processed
    make = client_returning(lambda p: NOT_IN_FILE)
    hist = [ChatTurn(role="user", text="what is the drain time parameter"), ChatTurn(role="assistant", text="R_DRAIN_TM is Drain Time [F1].")]
    answer_question("PH-SEED-XFR", "and its type?", hist, data, make(), SETTINGS)
    prompt = make.prompts[0]
    assert "R_DRAIN_TM" in prompt and "Engineer: what is the drain time parameter" in prompt


@needs_phase
def test_typographic_hyphens_quotes_and_spaced_citations_are_normalised(processed):
    """gpt-oss writes non-breaking hyphens, curly quotes and '[ F3 ]'; those must still match the facts and count as citations."""
    data, _ = processed

    def reply(p):
        fid = next(i for i, t in shown(p).items() if "names 5 phase classes" in t)
        return f"It names PH\u2011PROD\u2011INOC and \u2018PH-SEED-XFR\u2019 [ {fid} ]."

    a = answer_question("PH-SEED-XFR", "Which phase classes does the hold logic name?", [], data, client_returning(reply)(), SETTINGS)
    assert a.grounded and a.unsupported == [] and len(a.citations) == 1
    assert "PH-PROD-INOC" in a.answer and "\u2011" not in a.answer
    a = answer_question("PH-SEED-XFR", "Which phase classes does the hold logic name?", [], data,
                        client_returning(lambda p: f"Several. [{', '.join(list(shown(p))[:2])}]")(), SETTINGS)
    assert len(a.citations) == 2


def test_unsupported_claims_only_flags_what_the_facts_lack():
    f = Fact(id="F1", kind="alarm", section="6.1.6", text="Alarm MODULE_ALM: priority CRITICAL-PROCESS, 3 enabled.", block_path="ALARMS", chunk_file="a", start_line=1, end_line=2)
    assert unsupported_claims("MODULE_ALM is CRITICAL-PROCESS [F1]", [f]) == []
    assert unsupported_claims("MODULE_ALM is ADVISORY and OTHER_ALM has 7 [F1]", [f]) == ["ADVISORY", "OTHER_ALM", "7"]


@needs_phase
def test_the_api_answers_for_a_processed_class_and_refuses_politely_otherwise(processed, monkeypatch, tmp_path):
    data, _ = processed
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_API_KEY", "test-key")
    monkeypatch.setenv("GENAI_MODEL_CHAT", "fake-chat")
    make = client_returning(lambda p: f"7 of 16 hold conditions are in use [{next(i for i, t in shown(p).items() if '7 of 16 hold conditions are in use' in t)}].")
    c = TestClient(create_app(data, client_factory=lambda settings: make(settings)))
    r = c.post("/modules/PH-SEED-XFR/chat", json={"question": "which hold conditions are in use"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["grounded"] is True and body["citations"][0]["section"] == "6.1.8" and body["model"] == "fake-chat"
    assert c.post("/modules/NOPE/chat", json={"question": "x"}).status_code == 404
    assert c.post("/modules/PH-SEED-XFR/chat", json={"question": ""}).status_code == 422
    monkeypatch.delenv("GENAI_API_KEY")
    monkeypatch.setattr("src.config.load_dotenv", lambda *a, **k: None, raising=False)
    assert c.post("/modules/PH-SEED-XFR/chat", json={"question": "x"}).status_code == 503


@needs_phase
@pytest.mark.parametrize("name, kind", [p for p in all_files() if p.values[0] in ("PH-SEED-XFR", "_EM-CIPDRN-CL")])
def test_upload_then_ask_works_for_both_kinds(tmp_path, monkeypatch, name, kind):
    """The whole route a user takes: upload a file, wait for the report, ask a question about it. No real model."""
    monkeypatch.delenv("MOCK_MODE", raising=False)
    monkeypatch.setenv("GENAI_API_KEY", "test-key")
    monkeypatch.setenv("GENAI_MODEL_CHAT", "fake-chat")
    monkeypatch.setenv("GENAI_MODEL_EXTRACT_ENABLED", "0")        # the upload itself runs code-only; only the chat uses the (scripted) model
    make = client_returning(lambda p: f"Here is what the file says [{next(iter(shown(p)))}].")
    c = TestClient(create_app(tmp_path / "data", client_factory=lambda settings: make(settings)))
    r = c.post(f"/upload?filename={name}.fhx", content=(INPUT / f"{name}.fhx").read_bytes())
    assert r.status_code == 202, r.text
    jid = r.json()["job_id"]
    for _ in range(600):
        s = c.get(f"/jobs/{jid}").json()
        if s["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert s["status"] == "done", s
    assert s["summary"]["kind"] == kind and s["summary"]["stats"] and s["elapsed_s"] < 60
    assert any(m["module_class"] == name and m["kind"] == kind for m in c.get("/modules").json())
    pdf = c.get(f"/jobs/{jid}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    a = c.post(f"/jobs/{jid}/chat", json={"question": "what does this class do"})
    assert a.status_code == 200 and a.json()["citations"], a.text


def test_chat_settings_fall_back_to_the_generate_model():
    s = Settings(base_url="https://genai.rcac.purdue.edu", model_generate="g", model_extract="e")
    assert s.chat_model == "g" and dataclasses.replace(s, model_chat="c").chat_model == "c"


def test_full_width_citation_brackets_are_understood_and_counting_questions_find_the_totals():
    from src.chat.answer import _CITE, _PLAIN
    from src.chat.index import Fact, Ranker

    assert _CITE.search("Six steps 【F3】.".translate(_PLAIN)).group(1) == "F3"
    facts = [Fact(id="F1", kind="logic", section="6.1.3", text="RUN_LOGIC is an instance of X: 35 steps, 182 actions.", block_path="RUN_LOGIC", chunk_file=None, start_line=1, end_line=1)]
    facts += [Fact(id=f"F{i}", kind="step", section="6.1.3", text=f"Step S{i} of the run logic has steps steps run logic", block_path="RUN_LOGIC", chunk_file=None, start_line=i, end_line=i) for i in range(2, 40)]
    assert Ranker(facts).top("How many steps does the run logic have?", k_facts=5)[0].id == "F1"
