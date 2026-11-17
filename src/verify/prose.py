"""Generated prose may only use tags, numbers and paths that exist in the extracted module."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.schemas import Section
from src.verify.provenance import iter_provenance
from src.verify.report import VerifyReport

if TYPE_CHECKING:  # prose verification never needs chunk files at runtime unless a store is passed in
    from src.ingest.store import ChunkStore

TAG_RE = re.compile(r"[A-Z][A-Z0-9_]{2,}")
PATH_RE = re.compile(r"'\^?/[^']+'")
EQUIP_RE = re.compile(r"[A-Z]{2}-\d{4}-\d{3}")
NUM_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])")
_WORDS = {w: str(i) for i, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen"])}
_WORDS.update({"thirty-two": "32", "twenty": "20", "thirty": "30"})
_WORD_RE = re.compile(r"\b(" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_TAG_AT_END = re.compile(r"\s*\[([^\[\]]+)\]\s*$")


def _strings(o, out: list[str]) -> None:
    if isinstance(o, dict):
        for k, v in o.items():
            if k != "provenance":
                _strings(v, out)
    elif isinstance(o, list):
        for x in o:
            _strings(x, out)
    elif isinstance(o, bool) or o is None:
        return
    elif isinstance(o, str):
        out.append(o.replace('""', '"'))
    else:
        out.append(f"{o:g}" if isinstance(o, float) else str(o))


def _phase_corpus(phase) -> tuple[str, set[str]]:
    parts: list[str] = []
    _strings(phase.model_dump(), parts)
    n = len(phase.fail_logic)
    derived = {len(phase.logics), len(phase.parameters), n, len(phase.hold_conditions), len(phase.sentinels), len(phase.phase_references),
               sum(h.configured for h in phase.hold_conditions), sum(x.configured for x in phase.sentinels), phase.metadata.partners}
    derived |= {len(lg.steps) for lg in phase.logics} | {sum(len(s.actions) for s in lg.steps) for lg in phase.logics}
    derived |= {sum(1 for x in phase.parameters if x.direction == d) for d in {x.direction for x in phase.parameters}}
    derived |= set(range(1, n + 1))
    return "\n".join(parts), {str(x) for x in derived}


def corpus(module) -> tuple[str, set[str]]:
    """All text the prose may legitimately quote, and the numbers derived from counts of extracted items."""
    if module.kind == "phase":
        return _phase_corpus(module)
    parts: list[str] = []
    d = module.model_dump()
    _strings(d, parts)
    parts += [str(k) for k in d["enumeration"]]
    text = "\n".join(parts)
    hold = sum(1 for m in module.monitors if m.kind == "hold")
    derived = {len(module.commands), len(module.alarms), len(module.monitors), hold, len(module.monitors) - hold,
               sum(1 for m in module.monitors if m.configured), len(module.fail_logic), len(module.history),
               len(module.embedded_modules), len(module.enumeration)}
    derived |= {len(c.steps) for c in module.commands} | {len(s.actions) for c in module.commands for s in c.steps}
    derived |= {len(module.monitors) - sum(1 for m in module.monitors if m.configured) - hold + hold}
    derived |= {sum(1 for m in module.monitors if m.kind == "hold" and not m.configured),
                sum(1 for m in module.monitors if m.kind == "sentinel" and not m.configured)}
    derived |= set(range(1, len(module.fail_logic) + 1))
    return text, {str(x) for x in derived}


_TAGGED = re.compile(r"(?P<body>[^\[\]]+?)(?P<tags>(?:\s*\[[^\[\]]+\])+)\s*(?P<punct>[.!?])?", re.DOTALL)


def split_sentences(text: str) -> tuple[list[tuple[str, list[str]]], str]:
    """Split model text into ``(sentence, [block paths])`` pairs.

    A sentence is the text up to a run of ``[path]`` tags; the tags may come before or after the full stop. Several
    tagged sentences in one string are returned separately. Any trailing text without a tag is returned as the second
    value so the caller can reject it.
    """
    out: list[tuple[str, list[str]]] = []
    pos = 0
    for m in _TAGGED.finditer(text):
        if text[pos:m.start()].strip():
            break
        body = m.group("body").strip()
        paths = [p.strip() for g in re.findall(r"\[([^\[\]]+)\]", m.group("tags")) for p in g.split(",")]
        if body and body[-1] not in ".!?":
            body += m.group("punct") or "."
        out.append((body, paths))
        pos = m.end()
    return out, text[pos:].strip()


def split_tag(text: str) -> tuple[str, list[str]]:
    """Split a trailing ``[path][path]`` tag off a sentence (kept for single-sentence callers)."""
    parts, rest = split_sentences(text)
    if len(parts) == 1 and not rest:
        return parts[0][0], parts[0][1]
    while (m := _TAG_AT_END.search(text)):
        text = text[: m.start()]
    return text.strip(), []


def verify_prose(section: Section, module, store: ChunkStore | None = None) -> VerifyReport:
    """Reject sentences that use a tag, path, number or provenance the extracted module does not contain."""
    r = VerifyReport()
    text, derived = corpus(module)
    known = {p.block_path for _, p in iter_provenance(module)}
    for i, sent in enumerate(section.sentences):
        where = f"{section.number}.sentences[{i}]"
        body = sent.text
        found = set(TAG_RE.findall(body)) | set(PATH_RE.findall(body)) | set(EQUIP_RE.findall(body))
        for tok in sorted(found):
            r.check(tok in text or tok.strip("'") in text, "prose_token", where, "token present in extracted JSON", tok, sentence=body)
        stripped = PATH_RE.sub(" ", TAG_RE.sub(" ", body))
        nums = set(NUM_RE.findall(stripped)) | {_WORDS[w.lower()] for w in _WORD_RE.findall(stripped)}
        for num in sorted(nums):
            r.check(num in derived or re.search(rf"(?<![\w.]){re.escape(num)}(?![\w])", text) is not None,
                    "prose_number", where, "number present in extracted JSON", num, sentence=body)
        r.check(bool(sent.provenance), "prose_provenance", where, "at least one provenance", "none", sentence=body)
        for p in sent.provenance:
            ok = (store.resolve(p.block_path) is not None) if store else any(
                p.block_path == k or k.startswith(p.block_path + "/") or p.block_path.startswith(k + "/") for k in known)
            r.check(ok, "prose_provenance", where, "provenance resolves", p.block_path, sentence=body)
    return r
