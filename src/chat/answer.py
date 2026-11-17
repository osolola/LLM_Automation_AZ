"""Answer an engineer's question about one processed file, using only facts built from the verified data.

Code picks the facts (BM25), the model words the answer from them, and code then checks the answer: every id it cites must
be one it was shown, and every tag, path and number in it must appear in the facts it cited. Whatever fails that check is
reported next to the answer rather than hidden, so an engineer can see what is not backed by the file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from src.chat.index import Fact, Ranker, tokens
from src.config import Settings
from src.llm.client import LLMClient
from src.verify.prose import EQUIP_RE, NUM_RE, PATH_RE, TAG_RE

PROMPT = Path(__file__).parent / "prompts" / "chat.md"
NOT_IN_FILE = "That is not in the file."
_CITE = re.compile(r"\[\s*((?:F|C)\d+(?:\s*[,;]\s*(?:F|C)\d+)*)\s*\]")
_ID = re.compile(r"(?:F|C)\d+")
# models like to write typographic characters; the facts use plain ones, so compare on plain ones
_PLAIN = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"',
                        "\u201d": '"', "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u2264": "<=", "\u2265": ">=",
                        "\u3010": "[", "\u3011": "]", "\uff3b": "[", "\uff3d": "]"})
HISTORY_TURNS = 6
HISTORY_CHARS = 600


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1500)
    history: list[ChatTurn] = []


class Citation(BaseModel):
    id: str
    kind: str
    section: str
    block_path: str
    chunk_file: str | None
    start_line: int | None
    end_line: int | None
    text: str


class ChatAnswer(BaseModel):
    answer: str
    citations: list[Citation]
    unsupported: list[str]      # tags, paths or numbers in the answer that none of the cited facts contain
    grounded: bool              # True when the answer cites facts and every checked token is in them (or says it is not in the file)
    model: str
    facts_shown: int


class ChatUnavailable(RuntimeError):
    """No facts for this class yet, or no chat model configured."""


def facts_path(data: Path, cls: str) -> Path:
    return data / "generated" / f"{cls}.facts.json"


def write_facts(facts: list[Fact], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([f.model_dump() for f in facts], indent=1), encoding="utf-8")


def load_facts(data: Path, cls: str) -> list[Fact]:
    p = facts_path(data, cls)
    if not p.exists():
        raise ChatUnavailable(f"no facts for {cls}: process its .fhx file first")
    return [Fact.model_validate(x) for x in json.loads(p.read_text(encoding="utf-8"))]


def unsupported_claims(answer: str, cited: list[Fact], question: str = "") -> list[str]:
    """Tags, paths, equipment ids and numbers in ``answer`` that appear in neither the cited facts nor the question."""
    body = _CITE.sub(" ", answer)
    corpus = "\n".join([*(f.text for f in cited), question])
    found = set(TAG_RE.findall(body)) | set(PATH_RE.findall(body)) | set(EQUIP_RE.findall(body))
    bad = [t for t in sorted(found) if t not in corpus and t.strip("'") not in corpus]
    stripped = PATH_RE.sub(" ", TAG_RE.sub(" ", body))
    for n in sorted(set(NUM_RE.findall(stripped))):
        if not re.search(rf"(?<![\w.]){re.escape(n)}(?![\w])", corpus):
            bad.append(n)
    return bad


def _history_text(history: list[ChatTurn]) -> str:
    turns = history[-HISTORY_TURNS:]
    if not turns:
        return "(none)"
    return "\n".join(f"{'Engineer' if t.role == 'user' else 'Assistant'}: {re.sub(r'\s+', ' ', t.text)[:HISTORY_CHARS]}" for t in turns)


def _span(c: Citation) -> str:
    """'10-39' for a range, '3' for one page; the label (lines, paragraphs, page 3) is already in ``section``."""
    if c.start_line is None:
        return ""
    return str(c.start_line) if c.start_line == c.end_line or c.section.startswith("page") else f"{c.start_line}-{c.end_line}"


def sources_line(cites: list[Citation]) -> str:
    parts = []
    for c in cites:
        if c.kind == "document":
            parts.append(f"{c.id}: {c.block_path}, {c.section} {_span(c)}")
            continue
        where = f"{c.block_path}" + (f", FHX lines {c.start_line}-{c.end_line}" if c.start_line is not None else "")
        parts.append(f"{c.id}: section {c.section} ({where})")
    return "Sources: " + "; ".join(parts) if parts else ""


def answer_question(cls: str, question: str, history: list[ChatTurn], data: Path, client: LLMClient, settings: Settings) -> ChatAnswer:
    """Pick facts for ``question``, let the model word an answer from them, then check the answer against what it cited."""
    model = settings.chat_model
    if not model:
        raise ChatUnavailable("no chat model is configured (set GENAI_MODEL_CHAT)")
    facts = load_facts(data, cls)
    last_user = next((t.text for t in reversed(history) if t.role == "user"), "")
    query = question + (" " + last_user if len(tokens(question)) < 6 else "")     # a short follow-up borrows the previous question's words
    shown = Ranker(facts).top(query)
    if not shown:
        return ChatAnswer(answer=NOT_IN_FILE, citations=[], unsupported=[], grounded=True, model=model, facts_shown=0)
    prompt = (PROMPT.read_text(encoding="utf-8").replace("<<HISTORY>>", _history_text(history))
              .replace("<<FACTS>>", "\n\n".join(f"[{f.id}] {f.text}" for f in shown)).replace("<<QUESTION>>", question.strip()))
    resp = client.complete(prompt, model=model, stage="chat", reasoning_effort=settings.reasoning_extract or None)
    text = _CITE.sub(lambda m: "".join(f"[{i}]" for i in _ID.findall(m.group(1))), resp.text.translate(_PLAIN).strip())
    by_id = {f.id: f for f in shown}
    ids = [i for i in dict.fromkeys(i for g in _CITE.findall(text) for i in _ID.findall(g)) if i in by_id]       # ids the model made up are dropped
    cited = [by_id[i] for i in ids]
    cites = [Citation(id=f.id, kind=f.kind, section=f.section, block_path=f.block_path, chunk_file=f.chunk_file, start_line=f.start_line,
                      end_line=f.end_line, text=f.text[:300]) for f in cited]
    if NOT_IN_FILE.rstrip(".").lower() in text.lower() and not cited:
        return ChatAnswer(answer=NOT_IN_FILE, citations=[], unsupported=[], grounded=True, model=model, facts_shown=len(shown))
    bad = unsupported_claims(text, cited or shown, question)
    answer = text + (("\n\n" + sources_line(cites)) if cites else "")
    return ChatAnswer(answer=answer, citations=cites, unsupported=bad, grounded=bool(cited) and not bad, model=model, facts_shown=len(shown))
