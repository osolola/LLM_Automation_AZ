"""The retrieval index behind the chat panel: small, citable facts built by code from the verified data.

Every verified object (a command, step, action, transition, alarm, failure check, phase parameter, hold condition ...)
becomes one :class:`Fact` that says what the object is in plain words, carries the report section it appears in, and
points at the FHX lines it came from. Windows of the raw export text are added as a fallback for questions about things
the verified data does not hold. A question is matched to the best few facts with BM25 (no model, no extra package), and
only those facts are shown to the model. The same data always gives the same index.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from src.generate.template import action_bullets
from src.ingest.store import ChunkStore
from src.schemas import Provenance, SpecDraft
from src.schemas.source import Strict

MAX_FACT_CHARS = 900
WINDOW_LINES = 40
WINDOW_CHARS = 2400
_TOKEN = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")
_STOP = {"the", "a", "an", "of", "to", "is", "are", "in", "on", "and", "or", "it", "what", "which", "how", "does", "do", "this", "that", "for", "with", "when",
         "then", "if", "be", "by", "at", "as", "from", "any", "all", "there", "why", "who", "can", "i", "me", "my", "tell", "about", "show", "give"}


class Fact(Strict):
    id: str                       # F12 = a verified fact, C7 = a window of the export text
    kind: str
    section: str                  # report section it appears in, e.g. 6.1.5
    text: str
    block_path: str
    chunk_file: str | None
    start_line: int | None        # FHX source lines
    end_line: int | None


def _stem(word: str) -> str:
    """A light plural / past-tense stem for plain words ('classes' -> 'class', 'failed' -> 'fail'). Identifiers are left alone."""
    if not word.isalpha() or len(word) <= 4:
        return word
    if word.endswith("sses"):
        return word[:-2]
    if word.endswith("ies"):
        return word[:-3] + "y"
    for suffix in ("ing", "ed", "s"):
        if word.endswith(suffix) and not word.endswith("ss") and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def tokens(text: str) -> list[str]:
    """Lowercase identifiers (HM_02, S0010, P_ACT_IDX.CV) plus their underscore parts, so 'hold monitor' reaches 'HM_01 ... hold'."""
    out: list[str] = []
    for t in _TOKEN.findall(text.lower()):
        if t in _STOP:
            continue
        t = _stem(t)
        out.append(t)
        for part in re.split(r"[_.]", t):
            if len(part) >= 3 and part != t and part not in _STOP:
                out.append(part)
    return out


def _clip(s: str, n: int = MAX_FACT_CHARS) -> str:
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _flat(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# ---- facts from the verified data ---------------------------------------------------------------------------------

def _em_facts(m):
    md = m.metadata
    yield ("metadata", "6.1.2", f"Class {md.name}: {md.description}. Category {md.category}; type {md.type}, sub type {md.sub_type}; scan period {md.period}; "
           f"signature policy {md.electronic_signature_policy}; last modified by {md.last_modified_by} at {md.last_modified_at}.", md.provenance)
    yield ("command", "6.1.2", f"Totals for {md.name}: {len(m.commands)} commands ({', '.join(c.name for c in m.commands)}); {len(m.alarms)} alarms; "
           f"{len(m.embedded_modules)} embedded modules; {len(m.fail_logic)} fail logic branches.", md.provenance)
    for e in m.embedded_modules:
        yield ("embedded module", "6.1.1", f"Embedded module {e.name} ({e.description}) is of class {e.module_class}, ownership {e.ownership}.", e.provenance)
    for c in m.commands:
        yield ("command", "6.1.5", f"Command {c.name} has value {c.enum_value}, block {c.block}, {'enabled' if c.enabled_default else 'disabled'} by default; "
               f"{len(c.steps)} steps, {sum(len(s.actions) for s in c.steps)} actions, {len(c.transitions)} transitions.", c.provenance)
        yield from _sfc_facts(c.name, "6.1.5", c.steps, c.transitions)
    for a in m.alarms:
        yield ("alarm", "6.1.6", f"Alarm {a.parameter}: priority {a.priority}, type {a.alarm_type}, {'enabled' if a.enabled else 'disabled'}, "
               f"{'exposed' if a.exposed else 'not exposed'}; tied to {', '.join(x for x in (a.alm_attr, a.param1, a.param2) if x)}.", a.provenance)
    conf = [x for x in m.monitors if x.configured]
    for x in conf:
        yield ("monitor", "6.1.6", f"Monitor slot {x.slot} ({x.description or 'no description'}) is a {x.kind} monitor in use, enabled by {', '.join(x.enabled_by)}.", x.provenance)
    yield ("monitor", "6.1.6", f"{len(conf)} of {len(m.monitors)} monitor slots are in use ({', '.join(x.slot for x in conf)}); the rest are unused template slots.",
           m.monitors[0].provenance if m.monitors else m.metadata.provenance)
    for h in m.history:
        yield ("history", "6.1.3", f"History collection for {h.parameter}: {'enabled' if h.enabled else 'disabled'}, every {h.sample_period_seconds} s, at least every "
               f"{h.record_at_least_every_minutes} min, {h.data_characteristic}, {h.data_representation}.", h.provenance)
    yield from _fail_facts(m.fail_logic, "6.1.6")


def _sfc_facts(owner: str, section: str, steps, transitions):
    for st in steps:
        yield ("step", section, f"{owner} step {st.name} ({st.description}){' is the initial step' if st.is_initial else ''}; {len(st.actions)} actions.", st.provenance)
        for a in st.actions:
            effects = " ".join(action_bullets(a))
            extra = (f" Waits until {_flat(a.confirm_expression)}." if a.confirm_expression else "") + (f" Delay: {_flat(a.delay_expression)}." if a.delay_expression else "")
            yield ("action", section, f"{owner} step {st.name} action {a.id} ({a.description}): {effects}{extra} Expression: {_flat(a.expression)}", a.provenance)
    for t in transitions:
        yield ("transition", section, f"{owner} transition {t.name} ({t.description}) fires when {_flat(t.expression)}.", t.provenance)


def _fail_facts(branches, section: str):
    for b in branches:
        via = f" It is only reached when {'; '.join(_flat(v) for v in b.reached_via)}." if b.reached_via else ""
        yield ("failure check", section, f"Failure check {b.order}: if {_flat(b.condition)}, the failure is set to {b.fail_value}"
               f"{'' if b.failure_text in ('', chr(34) * 2) else ' with text ' + _flat(b.failure_text)}.{via}", b.provenance)


_LOGIC_SECTION = {"RUN_LOGIC": "6.1.3", "HOLD_LOGIC": "6.1.4", "STOP_LOGIC": "6.1.5", "ABORT_LOGIC": "6.1.6", "RESTART_LOGIC": "6.1.7"}


def _phase_facts(p):
    md = p.metadata
    yield ("metadata", "6.1.1", f"Phase class {md.name}: {md.description}. Category {md.category}; {md.partners} phase partners; signature policy "
           f"{md.electronic_signature_policy}; last modified by {md.last_modified_by} at {md.last_modified_at}.", md.provenance)
    yield ("logic", "6.1.1", f"Totals for {md.name}: {len(p.parameters)} parameters; {len(p.logics)} logics ({', '.join(lg.name + ' ' + str(len(lg.steps)) + ' steps' for lg in p.logics)}); "
           f"{sum(1 for h in p.hold_conditions if h.configured)} hold conditions in use of {len(p.hold_conditions)}; {len(p.fail_logic)} fail logic branches.", md.provenance)
    if p.phase_references:
        yield ("phase reference", "6.1.2", f"The logic names {len(p.phase_references)} phase classes: {', '.join(r.name for r in p.phase_references)}. The export has "
               "no list of phase partners.", p.phase_references[0].provenance)
    for r in p.phase_references:
        yield ("phase reference", "6.1.2", f"The logic names the phase class {r.name} in {', '.join(r.referenced_in)}.", r.provenance)
    for lg in p.logics:
        sec = _LOGIC_SECTION.get(lg.name, "6.1.3")
        yield ("logic", sec, f"{lg.name} ({lg.description}) is an instance of the composite {lg.definition}: {len(lg.steps)} steps, "
               f"{sum(len(s.actions) for s in lg.steps)} actions, {len(lg.transitions)} transitions.", lg.provenance)
        yield from _sfc_facts(lg.name, sec, lg.steps, lg.transitions)
    yield from _fail_facts(p.fail_logic, "6.1.8")
    used = [h for h in p.hold_conditions if h.configured]
    if p.hold_conditions:
        yield ("hold condition", "6.1.8", f"{len(used)} of {len(p.hold_conditions)} hold conditions are in use: {', '.join(h.slot for h in used)}.",
               used[0].provenance if used else p.hold_conditions[0].provenance)
    for h in p.hold_conditions:
        state = "in use" if h.configured else "unused (the condition is the constant FALSE)"
        yield ("hold condition", "6.1.8", f"Hold condition {h.slot} ({h.description or 'no description'}) is {state}. Condition: {_flat(h.expression)}", h.provenance)
    for x in p.sentinels:
        yield ("sentinel", "6.1.8", f"Sentinel monitor {x.slot} watches {x.monitored} through {x.condition_ref}"
               f"{' and sets failed from ' + x.failed_ref if x.failed_ref else ''}; {'linked' if x.configured else 'not linked'}.", x.provenance)
    for x in p.parameters:
        yield ("parameter", "6.1.9", f"Phase parameter {x.name} ({x.description or 'no description'}): type {x.type}, direction {x.direction}, group {x.group}.", x.provenance)
    for a in p.alarms:
        yield ("alarm", "6.1.8", f"Alarm {a.parameter}: priority {a.priority}, type {a.alarm_type}.", a.provenance)


def _located(store: ChunkStore, prov: Provenance) -> tuple[str | None, int | None, int | None]:
    if prov.start_line is not None and prov.end_line is not None:
        return prov.chunk_file, prov.start_line, prov.end_line
    e = store.resolve(prov.block_path)
    return (e.file, e.start_line, e.end_line) if e else (prov.chunk_file, None, None)


def build_index(module, draft: SpecDraft, store: ChunkStore) -> list[Fact]:
    """Every verified object as a fact (F1, F2 ...), the review questions, then windows of the export text (C1, C2 ...)."""
    gen = _phase_facts(module) if module.kind == "phase" else _em_facts(module)
    facts: list[Fact] = []
    for kind, section, text, prov in gen:
        f, a, b = _located(store, prov)
        facts.append(Fact(id=f"F{len(facts) + 1}", kind=kind, section=section, text=_clip(text), block_path=prov.block_path, chunk_file=f, start_line=a, end_line=b))
    for fl in draft.flags:
        prov = fl.provenance[0] if fl.provenance else Provenance(block_path="HEADER")
        f, a, b = _located(store, prov)
        facts.append(Fact(id=f"F{len(facts) + 1}", kind="review question", section="Appendix A", text=_clip(f"Review question {fl.id}: {fl.question} {fl.detail}"),
                          block_path=prov.block_path, chunk_file=f, start_line=a, end_line=b))
    n = 0
    for e in store.entries:
        if e.role != "sub":
            continue
        lines = store.text(e).split("\n")
        for i in range(0, len(lines), WINDOW_LINES):
            chunk = lines[i: i + WINDOW_LINES]
            real = [x for x in e.lines[i: i + WINDOW_LINES] if x is not None]
            if not real or not "".join(chunk).strip():
                continue
            n += 1
            facts.append(Fact(id=f"C{n}", kind="source", section="export text", text=_clip("\n".join(chunk), WINDOW_CHARS), block_path=e.name,
                              chunk_file=e.file, start_line=min(real), end_line=max(real)))
    return facts


# ---- ranking ------------------------------------------------------------------------------------------------------

_COUNTING = re.compile(r"\b(how many|number of|count|total)\b", re.I)


class Ranker:
    """BM25 over the facts. Built once per question set; cheap enough to rebuild per request for a few thousand facts."""

    def __init__(self, facts: list[Fact], k1: float = 1.5, b: float = 0.75) -> None:
        self.facts, self.k1, self.b = facts, k1, b
        self.tf = [Counter(tokens(f"{f.id} {f.text}")) for f in facts]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1.0
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(facts)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def scores(self, question: str) -> list[float]:
        q = [t for t in dict.fromkeys(tokens(question)) if t in self.idf]
        out = []
        for c, ln in zip(self.tf, self.len):
            s = 0.0
            for t in q:
                f = c.get(t, 0)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * ln / self.avg))
            out.append(s)
        return out

    def top(self, question: str, k_facts: int = 12, k_source: int = 4) -> list[Fact]:
        sc = self.scores(question)
        order = sorted(range(len(self.facts)), key=lambda i: (-sc[i], i))
        facts = [self.facts[i] for i in order if sc[i] > 0 and self.facts[i].id.startswith("F")][:k_facts]
        if _COUNTING.search(question):          # "how many steps ...": the totals live in the logic and command summaries, so always offer the best of those
            totals = [self.facts[i] for i in order if sc[i] > 0 and self.facts[i].kind in ("logic", "command")][:3]
            facts = totals + [f for f in facts if f not in totals][: max(0, k_facts - len(totals))]
        source = [self.facts[i] for i in order if sc[i] > 0 and self.facts[i].id.startswith("C")][:k_source]
        return facts + source
