"""One scripted endpoint that answers extraction, generation and review prompts. Models named bad-* misbehave."""

import json

import httpx
from fakegen import good
from fakellm import SETTINGS, FakeModel

from src.llm.client import LLMClient


def router(chunk_dir, tamper=None):
    ex = FakeModel(chunk_dir, tamper=tamper)

    def handler(req):
        body = json.loads(req.content)
        model, prompt = body["model"], body["messages"][-1]["content"]
        bad = model.startswith("bad")
        if prompt.startswith("You are transcribing"):
            if bad and "transcribe ONE branch" in prompt:
                out = ex.answer(prompt)
                out["fail_value"] = "'_EM_FAILURES:OK'"       # wrong value: far from the source, so it cannot be snapped
            elif bad and "transcribe a batch of actions" in prompt:
                import re
                out = ex.answer(prompt)
                step = re.search(r"step `(\w+)`", prompt).group(1)
                for a in out["actions"]:
                    if a["id"] == "A0020" and step == "S0010":
                        a["expression"] = a["expression"].replace("'", "")             # near-copy: snapped back to the source
                    if a["id"] == "A0020" and step == "S0000" and "COMMAND_00001" in prompt:
                        a["confirm_expression"] = None                                  # omission (CLOSED S0000/A0020): not snappable
            else:
                out = ex.answer(prompt)
        elif prompt.startswith("You write one part"):
            out = good(prompt, ex.m)
            if bad and "Part A" in prompt:
                out["paragraphs"][0][0]["text"] = "Any of these conditions causes a failure. [MODULE_CLASS/FAIL_EXPRESSION]"
            if bad and "describe the command below" in prompt:
                out["paragraphs"][0][0]["text"] = "The command talks to the PLC. [COMMAND_00001]"
        elif prompt.startswith("You review a draft"):
            if bad:
                out = {"flags": []}
            else:
                out = {"flags": [
                    {"category": "contradiction", "summary": "Is the 97 second delay in 6.1.5 intended?", "detail": "97 is not in the configuration",
                     "question": "Confirm 97.", "provenance": ["COMMAND_00000"]},
                    {"category": "internal", "summary": "Are the failure checks in the right order?", "detail": "BRANCH_2 is described before BRANCH_1",
                     "question": "Confirm the order of BRANCH_1 and BRANCH_2.", "provenance": ["MODULE_CLASS/FAIL_EXPRESSION"]},
                    {"category": "omission", "summary": "Should HORN_ALM be described?", "detail": "HORN_ALM missing",
                     "question": "Confirm HORN_ALM.", "provenance": ["ALARMS/HORN_ALM"]}]}
        else:
            raise AssertionError(prompt[:80])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    return LLMClient(SETTINGS, log_dir=chunk_dir.parent / "calls", transport=httpx.MockTransport(handler), backoff_s=0)


