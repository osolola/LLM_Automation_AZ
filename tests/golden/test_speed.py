"""Parallel calls must give exactly the same results as sequential ones; the cache must be exact."""

import dataclasses
import json

import httpx
import pytest
from conftest import needs_fhx
from fakegen import FakeWriter
from fakellm import SETTINGS, FakeModel

from src.extract.runner import extract_module
from src.generate.runner import generate_draft
from src.ingest.store import ChunkStore
from src.llm.client import LLMClient
from src.verify.oracle import build_oracle

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def store(chunk_dir):
    return ChunkStore(chunk_dir)


def settings(n):
    return dataclasses.replace(SETTINGS, max_concurrency=n)


def test_parallel_extraction_equals_sequential_and_keeps_report_order(chunk_dir, store, tmp_path):
    seq = extract_module(store, FakeModel(chunk_dir).client(tmp_path / "a"), settings(1))
    par = extract_module(store, FakeModel(chunk_dir).client(tmp_path / "b"), settings(6))
    assert par.ok and seq.ok
    assert par.module == seq.module
    assert [s.section for s in par.stats] == [s.section for s in seq.stats]
    assert [s.section for s in par.stats][:2] == ["metadata", "enumeration"] and par.stats[-1].section == "fail_logic:6"
    assert [sn.path for sn in par.snaps] == [sn.path for sn in seq.snaps]


def test_commands_never_start_before_the_enumeration_and_monitors_after_the_commands(chunk_dir, store, tmp_path):
    fm = FakeModel(chunk_dir)
    extract_module(store, fm.client(tmp_path), settings(6))
    first = {s.split(":")[0] if s.startswith("command") else s: i for i, s in reversed(list(enumerate(fm.calls)))}
    assert first["enumeration"] < first["command"]
    last_command = max(i for i, s in enumerate(fm.calls) if s.startswith("command"))
    assert fm.calls.index("monitors") > last_command


def test_monitors_prompt_uses_the_small_chunk_and_provenance_still_resolves(chunk_dir, store):
    slots = store.by_name("MONITOR_SLOTS")
    full = store.by_name("MONITOR")
    assert len(store.text(slots)) < len(store.text(full)) / 4 and len(store.text(slots)) < 8000
    assert 'ATTRIBUTE_INSTANCE NAME="HM01/DESC"' in store.text(slots) and 'ATTRIBUTE NAME="SM_16"' in store.text(slots)
    assert store.resolve("MONITOR/HM_01").name == "MONITOR"
    m = build_oracle(chunk_dir)
    assert [x.slot for x in m.monitors if x.configured] == ["HM_01", "SM_01"]


def test_parallel_generation_keeps_section_and_paragraph_order(chunk_dir, tmp_path):
    m = build_oracle(chunk_dir)
    one = generate_draft(m, FakeWriter(m).client(tmp_path / "a"), settings(1))
    many = generate_draft(m, FakeWriter(m).client(tmp_path / "b"), settings(6))
    strip = lambda d: [(s.number, [(x.text, x.paragraph) for x in s.sentences]) for s in d.sections]  # noqa: E731
    assert strip(one) == strip(many) and [f.id for f in one.flags] == [f.id for f in many.flags]


def test_cache_returns_the_identical_answer_without_calling_the_model(tmp_path):
    n = []

    def h(req):
        n.append(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"prompt_tokens": 9, "completion_tokens": 4}})

    c = LLMClient(dataclasses.replace(SETTINGS, cache=True), log_dir=tmp_path / "calls", transport=httpx.MockTransport(h), backoff_s=0)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    a = c.complete("same prompt", model="m", schema=schema)
    b = c.complete("same prompt", model="m", schema=schema)
    assert len(n) == 1 and a.parsed == b.parsed == {"ok": True} and (a.cached, b.cached) == (False, True) and b.latency_ms == 0
    c.complete("different prompt", model="m", schema=schema)
    c.complete("same prompt", model="other-model", schema=schema)
    assert len(n) == 3                                     # the key includes the prompt and the model
    logs = [json.loads(p.read_text()) for p in sorted((tmp_path / "calls").glob("*.json"))]
    assert [x["cached"] for x in logs].count(True) == 1    # the cache hit is still written to the audit log


def test_unparseable_answers_are_never_cached(tmp_path):
    n = []

    def h(req):
        n.append(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}], "usage": {}})

    c = LLMClient(dataclasses.replace(SETTINGS, cache=True), log_dir=tmp_path / "calls", transport=httpx.MockTransport(h), backoff_s=0)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    c.complete("x", model="m", schema=schema)
    c.complete("x", model="m", schema=schema)
    assert len(n) >= 2


def test_the_page_tells_you_when_the_server_is_not_running():
    html = open("src/api/static/index.html", encoding="utf-8").read()
    assert "uv run dds serve" in html and "/health" in html and "failedPolls" in html


def test_monitors_are_told_the_real_command_names_even_when_the_model_got_them_wrong(chunk_dir, store, tmp_path):
    """Regression: the enablers hint was built from the model's wrong names ('COMMAND_00001'), so enabled_by came back wrong."""
    def wrong_name(payload):
        payload["name"] = "Run Composite for Command Driven EM"
        return payload

    fm = FakeModel(chunk_dir, tamper={f"command:COMMAND_0000{i}": wrong_name for i in range(3)})
    seen = []
    orig = fm.answer
    fm.answer = lambda p: (seen.append(p) if "32 monitor slots" in p else None) or orig(p)
    res = extract_module(store, fm.client(tmp_path), settings(4))
    assert res.ok and [c.name for c in res.module.commands] == ["HOLD", "CLOSED", "CIP"]
    assert '"HM_01": ["CLOSED", "CIP"]' in seen[0]
    assert {s.path for s in res.snaps} >= {"commands[0].name", "commands[1].name", "commands[2].name"}
