"""Separate chain-of-thought from the answer. Must run before any text reaches the document (rule 7)."""

from __future__ import annotations

import re

_PAIRED = re.compile(r"<(think|thinking)>(.*?)</\1>", re.DOTALL | re.IGNORECASE)
_CLOSE = re.compile(r"</(think|thinking)>", re.IGNORECASE)
_OPEN = re.compile(r"<(think|thinking)>", re.IGNORECASE)


def strip_reasoning(text: str) -> tuple[str, str | None]:
    """Split ``text`` into ``(answer, reasoning)``.

    Handles ``<think>...</think>``, ``<thinking>...</thinking>``, a closing tag with no opening tag
    (everything before it is reasoning), and an opening tag that never closes (output was cut off,
    so everything after it is reasoning and the answer is whatever came before).
    """
    reasoning: list[str] = []

    def grab(m: re.Match) -> str:
        reasoning.append(m.group(2).strip())
        return ""

    answer = _PAIRED.sub(grab, text)
    m = _CLOSE.search(answer)
    if m:  # orphan closing tag
        reasoning.append(answer[: m.start()].strip())
        answer = answer[m.end():]
    m = _OPEN.search(answer)
    if m:  # unclosed opening tag
        reasoning.append(answer[m.end():].strip())
        answer = answer[: m.start()]
    joined = "\n\n".join(r for r in reasoning if r)
    return answer.strip(), (joined or None)
