"""Scripted stand-in for the generation model. Grounded text built from the module; bad variants on request."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
from fakellm import SETTINGS

from src.llm.client import LLMClient
from src.schemas import EquipmentModule


def S(text, *paths):
    return {"text": text + "".join(f" [{p}]" for p in paths)}


def good(prompt: str, m: EquipmentModule):
    if "describe the command below" in prompt:
        name = re.search(r'"name": "(\w+)",\n "block"', prompt).group(1)
        c = next(c for c in m.commands if c.name == name)
        para = [S(f"The {c.name} command has enumeration value {c.enum_value}.", c.provenance.block_path)]
        for st in c.steps:
            for a in st.actions:
                para.append(S(f"In step {st.name}, action {a.id} is described as {a.description}.", a.provenance.block_path))
        for t in c.transitions:
            para.append(S(f"Transition {t.name} is described as {t.description}.", t.provenance.block_path))
        return {"paragraphs": [para]}
    if "Part A" in prompt:
        para = [S("The checks are made in evaluation order, evaluation stops at the first matching condition, and a later check is only "
                  "reached when every earlier condition is false.", "MODULE_CLASS/FAIL_EXPRESSION")]
        for b in m.fail_logic:
            para.append(S(f"Check {b.order} tests {b.condition} and sets FAIL to {b.fail_value}.", b.provenance.block_path))
        return {"paragraphs": [para]}
    if "Part B" in prompt:
        return {"paragraphs": [[S(f"Alarm {a.parameter} has priority {a.priority} and type {a.alarm_type}.", a.provenance.block_path)]
                               for a in m.alarms]}
    if "Part C" in prompt:
        conf = [x for x in m.monitors if x.configured]
        return {"paragraphs": [[
            S("The class provides 16 hold monitor slots and 16 sentinel monitor slots.", "MONITOR"),
            S(f"Exactly {len(conf)} of the {len(m.monitors)} slots are configured: " + " and ".join(x.slot for x in conf) + ".", conf[0].provenance.block_path),
            S("The remaining slots are unused template slots.", "MONITOR")]]}
    if "6.1.7" in prompt:
        e = m.embedded_modules[0]
        return {"paragraphs": [[
            S(f"This class is described as {m.metadata.description}.", "HEADER"),
            S(f"It drives the embedded module {e.name} of class {e.module_class}.", e.provenance.block_path),
            S("The selectable commands are " + ", ".join(c.name for c in m.commands) + ".", "HEADER")]]}
    raise AssertionError(prompt[:200])


class FakeWriter:
    def __init__(self, module: EquipmentModule, mutate=None) -> None:
        self.m, self.mutate, self.prompts = module, mutate, []

    def handler(self, req: httpx.Request) -> httpx.Response:
        prompt = json.loads(req.content)["messages"][-1]["content"]
        self.prompts.append(prompt)
        out = good(prompt, self.m)
        if self.mutate:
            out = self.mutate(prompt, out)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}], "usage": {}})

    def client(self, log_dir: Path) -> LLMClient:
        return LLMClient(SETTINGS, log_dir=log_dir, transport=httpx.MockTransport(self.handler), backoff_s=0)
