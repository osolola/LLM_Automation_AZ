import json

import httpx
import pytest

from src.config import Settings, assert_on_prem
from src.llm.client import LLMClient
from src.llm.reasoning import strip_reasoning
from src.llm.retry import ExtractionFailed, complete_validated
from src.schemas.source import Provenance

HOST = "https://genai.rcac.purdue.edu"
SECRET = "sk-super-secret"


def make(handler, tmp_path):
    s = Settings(base_url=HOST, api_key=SECRET)
    return LLMClient(s, log_dir=tmp_path, transport=httpx.MockTransport(handler), backoff_s=0, rate_wait_s=0)


def oa(content, **extra):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 3}, **extra})


def test_openai_path_strips_reasoning_logs_call_and_never_logs_key(tmp_path):
    seen = {}

    def h(req):
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return oa("<think>hmm</think>OK")

    c = make(h, tmp_path)
    r = c.complete("Reply OK", model="m1", system="sys", stage="t")
    assert r.text == "OK" and r.reasoning == "hmm" and r.transport == "openai"
    assert seen["auth"] == f"Bearer {SECRET}"
    assert seen["body"]["temperature"] == 0 and seen["body"]["stream"] is False
    logs = list(tmp_path.glob("*.json"))
    assert len(logs) == 1
    rec = json.loads(logs[0].read_text())
    assert rec["raw_response"].startswith("<think>") and rec["reasoning"] == "hmm" and rec["stage"] == "t"
    assert rec["prompt_tokens"] == 7 and rec["prompt_hash"] == r.prompt_hash
    assert SECRET not in logs[0].read_text()


def test_404_falls_back_to_ollama_and_is_remembered(tmp_path):
    paths = []

    def h(req):
        paths.append(req.url.path)
        if req.url.path == "/api/chat/completions":
            return httpx.Response(404)
        return httpx.Response(200, json={"message": {"content": "OK"}, "prompt_eval_count": 4, "eval_count": 2})

    c = make(h, tmp_path)
    assert c.complete("x", model="m").transport == "ollama"
    c.complete("y", model="m")
    assert paths == ["/api/chat/completions", "/ollama/api/chat", "/ollama/api/chat"]


def test_constrained_output_rejected_falls_back_to_prompt_schema(tmp_path):
    bodies = []

    def h(req):
        b = json.loads(req.content)
        bodies.append(b)
        if "response_format" in b:
            return httpx.Response(400, text="unsupported")
        return oa('{"ok": true}')

    c = make(h, tmp_path)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = c.complete("go", model="m", schema=schema)
    assert r.constrained is False and r.parsed == {"ok": True}
    assert "JSON Schema" in bodies[-1]["messages"][-1]["content"]
    c.complete("again", model="m", schema=schema)  # remembered: no constrained attempt this time
    assert "response_format" not in bodies[-1]


def test_validation_retry_feeds_error_back(tmp_path):
    replies = iter(["not json", '{"nope": 1}', '{"block_path": "COMMAND_00001"}'])
    prompts = []

    def h(req):
        prompts.append(json.loads(req.content)["messages"][-1]["content"])
        return oa(next(replies))

    obj, resp, n = complete_validated(make(h, tmp_path), "extract", model="m", schema=Provenance, stage="t")
    assert n == 3 and obj.block_path == "COMMAND_00001"
    assert "Validation error" in prompts[1] and "Validation error" in prompts[2]


def test_three_failures_raise_with_all_attempts(tmp_path):
    c = make(lambda req: oa("garbage"), tmp_path)
    with pytest.raises(ExtractionFailed) as e:
        complete_validated(c, "extract", model="m", schema=Provenance, stage="t")
    assert len(e.value.attempts) == 3


def test_server_errors_are_retried_then_raise(tmp_path):
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(503)

    from src.llm.client import LLMError

    with pytest.raises(LLMError):
        make(h, tmp_path).complete("x", model="m", max_retries=3)
    assert len(calls) == 3


def test_refuses_non_purdue_host(tmp_path):
    with pytest.raises(RuntimeError, match="non-Purdue"):
        LLMClient(Settings(base_url="https://api.example.com", api_key="k"), log_dir=tmp_path)
    assert_on_prem("https://genai.rcac.purdue.edu/api")


@pytest.mark.parametrize("raw,answer,reasoning", [
    ("<think>a</think>B", "B", "a"),
    ("<thinking>a\nb</thinking>\nB", "B", "a\nb"),
    ("a long chain of thought</think>B", "B", "a long chain of thought"),
    ("B<think>cut off mid-thought", "B", "cut off mid-thought"),
    ("<think>x</think>A<think>y</think>B", "AB", "x\n\ny"),
    ("plain", "plain", None),
])
def test_strip_reasoning(raw, answer, reasoning):
    assert strip_reasoning(raw) == (answer, reasoning)


def test_empty_constrained_reply_falls_back_and_is_remembered_per_model(tmp_path):
    bodies = []

    def h(req):
        b = json.loads(req.content)
        bodies.append(b)
        if "response_format" in b:
            return oa("")           # gpt-oss style: 200 OK, empty answer
        return oa('{"ok": true}')

    c = make(h, tmp_path)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = c.complete("go", model="gpt-oss", schema=schema)
    assert r.parsed == {"ok": True} and r.constrained is False
    c.complete("again", model="gpt-oss", schema=schema)
    assert "response_format" not in bodies[-1]
    c.complete("other model", model="phi4", schema=schema)  # another model still gets constrained output first
    assert "response_format" in bodies[-2]  # phi4's first request was constrained (then fell back, as the mock answers "")


def test_rate_limit_replies_are_waited_out_not_treated_as_failures(tmp_path):
    n = []

    def h(req):
        n.append(1)
        if len(n) <= 3:     # what GenAI Studio actually sends: HTTP 400 with a rate-limit message
            return httpx.Response(400, json={"detail": "Rate limit exceeded. Please try again later."})
        return oa("OK")

    assert make(h, tmp_path).complete("x", model="m").text == "OK" and len(n) == 4


def test_other_400s_still_fail_immediately(tmp_path):
    from src.llm.client import LLMError

    n = []

    def h(req):
        n.append(1)
        return httpx.Response(400, json={"detail": "model not found"})

    with pytest.raises(LLMError, match="model not found"):
        make(h, tmp_path).complete("x", model="m")
    assert len(n) == 1


def test_endless_rate_limiting_eventually_gives_up(tmp_path):
    from src.llm.client import MAX_RATE_RETRIES, LLMError

    n = []

    def h(req):
        n.append(1)
        return httpx.Response(429)

    with pytest.raises(LLMError, match="rate limit"):
        make(h, tmp_path).complete("x", model="m")
    assert len(n) == MAX_RATE_RETRIES + 1


def test_a_ui_is_told_when_a_call_is_waiting_out_a_rate_limit(tmp_path):
    n, said = [], []

    def h(req):
        n.append(1)
        return httpx.Response(400, json={"detail": "Rate limit exceeded."}) if len(n) == 1 else oa("OK")

    c = make(h, tmp_path)
    c.on_wait = said.append
    assert c.complete("x", model="m").text == "OK"
    assert len(said) == 1 and "rate limit" in said[0]
