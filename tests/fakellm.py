"""A scripted stand-in for GenAI Studio: answers each extraction prompt from the code-built oracle.

This tests plumbing (prompt rendering, retries, validation, provenance fill, verification). It says nothing
about how well a real model transcribes; that is what the bake-off measures.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from src.config import Settings
from src.llm.client import LLMClient
from src.verify.oracle import build_oracle

SETTINGS = Settings(base_url="https://genai.rcac.purdue.edu", api_key="test-key", model_extract="fake-extract",
                    model_generate="fake-generate", model_logic="fake-logic", model_review="fake-review", model_review_enabled=True)


def _null_locations(o):
    if isinstance(o, dict):
        if "block_path" in o and "chunk_file" in o:
            return {**o, "chunk_file": None, "start_line": None, "end_line": None}
        return {k: _null_locations(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_null_locations(x) for x in o]
    return o


class FakeModel:
    def __init__(self, chunk_dir: Path, tamper=None, fail_first: set[str] | None = None) -> None:
        self.m = build_oracle(chunk_dir)
        self.tamper = tamper or {}          # section -> function(payload) -> payload
        self.fail_first = fail_first or set()  # sections whose first answer is garbage
        self.calls: list[str] = []
        self.seen: dict[str, int] = {}

    def answer(self, prompt: str) -> dict | str:
        m = self.m
        phase = getattr(m, "kind", "em") == "phase"
        if "transcribe the class header" in prompt or "transcribe the phase class header" in prompt:
            section, payload = "metadata", m.metadata.model_dump(mode="json")
        elif "every phase parameter below" in prompt:
            section, payload = "parameters", {"parameters": [x.model_dump(mode="json") for x in m.parameters]}
        elif "transitions of the state logic" in prompt:
            block = re.search(r"transitions of the state logic `(\w+)`", prompt).group(1)
            lg = next(x for x in m.logics if x.name == block)
            section, payload = f"transitions:{block}", {"transitions": [t.model_dump(mode="json") for t in lg.transitions]}
        elif "hold conditions below" in prompt:
            section, payload = "hold_conditions", {"hold_conditions": [h.model_dump(mode="json") for h in m.hold_conditions]}
        elif "sentinel monitor links below" in prompt:
            section, payload = "sentinels", {"sentinels": [x.model_dump(mode="json") for x in m.sentinels]}
        elif "ENTRY of the named set" in prompt:
            section, payload = "enumeration", {"entries": [{"value": k, "name": v} for k, v in m.enumeration.items()]}
        elif "transcribe a batch of actions" in prompt:
            block, step = re.search(r"step `(\w+)` of (?:command|the state logic) `(\w+)`", prompt).groups()[::-1]
            idx = int(re.search(r"\(batch (\d+) of", prompt).group(1)) - 1
            ids = [x.strip() for x in re.search(r"the ids are ([^)]*)\)", prompt).group(1).split(",")]
            cmd = next(c for c in (m.logics if phase else m.commands) if (c.name if phase else c.block) == block)
            acts = [a for st in cmd.steps if st.name == step for a in st.actions if a.id in ids]
            section, payload = f"actions:{block}/{step}#{idx}", {"actions": [a.model_dump(mode="json") for a in acts]}
        elif "transcribe the transitions of command" in prompt:
            block = re.search(r"transitions of command `(COMMAND_\d+)`", prompt).group(1)
            cmd = next(c for c in m.commands if c.block == block)
            section, payload = f"transitions:{block}", {"enabled_default": cmd.enabled_default, "transitions": [t.model_dump(mode="json") for t in cmd.transitions]}
        elif "every alarm below" in prompt:
            section, payload = "alarms", {"alarms": [a.model_dump(mode="json") for a in m.alarms]}
        elif "32 monitor slots" in prompt:
            section, payload = "monitors", {"monitors": [x.model_dump(mode="json") for x in m.monitors]}
        elif "every history data point" in prompt:
            section, payload = "history", {"history": [h.model_dump(mode="json") for h in m.history]}
        elif "EVERY embedded module block" in prompt:
            section, payload = "embedded", {"embedded_modules": [e.model_dump(mode="json") for e in m.embedded_modules]}
        elif "transcribe ONE branch" in prompt:
            n = int(re.search(r"This is branch (\d+) of", prompt).group(1))
            b = m.fail_logic[n - 1]
            section, payload = f"fail_logic:{n}", {"condition": b.condition, "fail_value": b.fail_value, "failure_text": b.failure_text}
        else:
            raise AssertionError("unrecognized prompt: " + prompt[:200])
        self.calls.append(section)
        n = self.seen[section] = self.seen.get(section, 0) + 1
        if section in self.fail_first and n == 1:
            return "I'm sorry, here is some prose instead of JSON"
        payload = _null_locations(payload)
        if section in self.tamper:
            payload = self.tamper[section](payload)
        return payload

    def handler(self, req: httpx.Request) -> httpx.Response:
        prompt = json.loads(req.content)["messages"][-1]["content"]
        out = self.answer(prompt)
        text = out if isinstance(out, str) else json.dumps(out)
        return httpx.Response(200, json={"choices": [{"message": {"content": "<think>x</think>" + text}}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 50}})

    def client(self, log_dir: Path) -> LLMClient:
        return LLMClient(SETTINGS, log_dir=log_dir, transport=httpx.MockTransport(self.handler), backoff_s=0)
