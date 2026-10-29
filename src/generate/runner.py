"""Stage 3: verified EquipmentModule JSON -> spec prose with provenance.

This module never reads a chunk or an FHX file: its only input is the verified module.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from src.config import Settings
from src.llm.client import LLMClient
from src.llm.retry import ExtractionFailed, complete_validated
from src.schemas import EquipmentModule, Provenance, ReviewFlag, Section, Sentence, SpecDraft
from src.schemas.source import Strict
from src.verify.prose import split_sentences, verify_prose
from src.verify.provenance import iter_provenance
from src.verify.semantic import fail_labels, first_match_stated, labels_in_order

PROMPTS = Path(__file__).parent / "prompts"


class SentenceOut(Strict):
    text: str


class ParagraphsOut(Strict):
    paragraphs: list[list[SentenceOut]]


@dataclass
class Part:
    """One LLM call: its prompt data, the model to use, and the code checks its text must pass."""

    name: str
    prompt: str
    model: str
    fallback_path: str
    checks: Callable[[str, list[list[str]]], list[str]]


def _render(name: str, **vals: str) -> str:
    out = (PROMPTS / f"{name}.md").read_text(encoding="utf-8").replace("<<COMMON>>", (PROMPTS / "_common.md").read_text(encoding="utf-8"))
    for k, v in vals.items():
        out = out.replace(f"<<{k}>>", v)
    return out


def _dump(o) -> str:
    return json.dumps(o, indent=1, ensure_ascii=False)


# ---- code checks that need only the module -----------------------------------------------------------

def _check_command(cmd) -> Callable:
    def check(text: str, paras: list[list[str]]) -> list[str]:
        probs = [] if len(paras) == 1 else [f"write exactly one group of bullets (got {len(paras)} groups)"]
        probs += [f"step {s.name} is not mentioned" for s in cmd.steps if s.name not in text]
        if cmd.name not in text:
            probs.append(f"command name {cmd.name} is not mentioned")
        return probs
    return check


def _check_fail(module: EquipmentModule) -> Callable:
    def check(text: str, paras: list[list[str]]) -> list[str]:
        probs = []
        if not first_match_stated(text):
            probs.append("state explicitly that evaluation stops at the first matching condition and later checks are only reached when all earlier ones are false")
        if not labels_in_order(text, module):
            probs.append("describe the branches in evaluation order, mentioning each failure value: " + ", ".join(fail_labels(module)))
        return probs
    return check


def _check_alarms(module: EquipmentModule) -> Callable:
    return lambda text, paras: [f"alarm {a.parameter} is not described" for a in module.alarms if a.parameter not in text]


def _check_monitors(module: EquipmentModule) -> Callable:
    def check(text: str, paras: list[list[str]]) -> list[str]:
        probs = [f"configured monitor {m.slot} is not named" for m in module.monitors if m.configured and m.slot not in text]
        if "unused" not in text.lower():
            probs.append("say that the remaining slots are unused template slots")
        return probs
    return check


def _check_overview(text: str, paras: list[list[str]]) -> list[str]:
    n = sum(len(p) for p in paras)
    return [] if 3 <= n <= 5 and len(paras) == 1 else [f"write 3 to 5 bullets in one group (got {n} in {len(paras)} groups)"]


def plan_parts(module: EquipmentModule, settings: Settings) -> dict[str, list[Part]]:
    """The LLM calls that make up each section, in order."""
    gen, logic = settings.model_generate, settings.model_logic
    enum = json.dumps(module.enumeration)
    d = module.model_dump(mode="json")

    cmds = [Part(f"command:{c.name}", _render("commands", DATA=_dump(cd), ENUMERATION=enum), gen, c.provenance.block_path, _check_command(c))
            for c, cd in zip(module.commands, d["commands"])]

    hold = sum(m.kind == "hold" for m in module.monitors)
    conf = [m for m in module.monitors if m.configured]
    acts = {c.name: [(a.provenance.block_path, a.description) for s in c.steps for a in s.actions] for c in module.commands}
    summary = {
        "hold_slots": hold, "sentinel_slots": len(module.monitors) - hold, "total_slots": len(module.monitors),
        "configured": [{"slot": m.slot, "kind": m.kind, "description": m.description, "enabled_by": m.enabled_by,
                        "provenance": {"block_path": m.provenance.block_path},
                        "enabling_actions": [{"command": c, "block_path": bp, "description": ds} for c in m.enabled_by
                                             for bp, ds in acts[c] if f"{m.slot[:2]} {m.slot[3:]}" in ds or m.slot in ds]} for m in conf],
        "unused_slots": len(module.monitors) - len(conf),
    }
    sect = {
        "6.1.5": cmds,
        "6.1.6": [
            Part("fail_logic", _render("fail_logic", DATA=_dump(d["fail_logic"])), logic, "MODULE_CLASS/FAIL_EXPRESSION", _check_fail(module)),
            Part("alarms", _render("alarms", DATA=_dump(d["alarms"])), logic, module.alarms[0].provenance.block_path, _check_alarms(module)),
            Part("monitors", _render("monitors", DATA=_dump(summary), HOLD=str(hold), SENTINEL=str(summary["sentinel_slots"]),
                                     CONFIGURED=str(len(conf)), TOTAL=str(len(module.monitors))), logic,
                 conf[0].provenance.block_path if conf else "MONITOR", _check_monitors(module)),
        ],
        "6.1.7": [Part("overview", _render("overview", DATA=_dump({
            "metadata": d["metadata"], "embedded_modules": d["embedded_modules"], "enumeration": d["enumeration"],
            "commands": [{"name": c.name, "enum_value": c.enum_value, "provenance": {"block_path": c.provenance.block_path}} for c in module.commands]})),
            gen, "HEADER", _check_overview)],
    }
    return sect


# ---- running a part ----------------------------------------------------------------------------------

def _to_sentences(paras: list[list[SentenceOut]], known: dict[str, Provenance], fallback: str) -> tuple[list[Sentence], list[str]]:
    out: list[Sentence] = []
    untagged: list[str] = []
    for pi, para in enumerate(paras):
        for s in para:
            parts, rest = split_sentences(s.text)
            if rest or not parts:
                untagged.append(rest or s.text)
                if not parts and rest:
                    parts = [(rest, [fallback])]
            for body, paths in parts:
                if body:
                    out.append(Sentence(text=body, provenance=[known.get(p, Provenance(block_path=p)) for p in paths], paragraph=pi))
    return out, untagged


def run_part(part: Part, module: EquipmentModule, client: LLMClient, known: dict[str, Provenance]
             ) -> tuple[list[Sentence], list[str], int, list[str]]:
    """Generate a part, verify it, retry once with the specific problems.

    Returns ``(sentences, remaining_problems, calls, first_attempt_problems)``.
    """
    prompt, problems, calls, first = part.prompt, [], 0, []
    sentences: list[Sentence] = []
    for attempt in (1, 2):
        out, _, n = complete_validated(client, prompt, model=part.model, schema=ParagraphsOut, stage=f"generate:{part.name}")
        calls += n
        sentences, untagged = _to_sentences(out.paragraphs, known, part.fallback_path)
        draft = Section(heading="", number="", sentences=sentences)
        report = verify_prose(draft, module)
        problems = [f"sentence lacks a provenance tag: {u[:120]}" for u in untagged]
        problems += [f"{f.kind}: {f.found!r} in sentence: {f.sentence[:120] if f.sentence else ''}" for f in report.failures]
        text = " ".join(s.text for s in sentences)
        problems += part.checks(text, [[x.text for x in p] for p in out.paragraphs])
        if attempt == 1:
            first = list(problems)
        if not problems:
            return sentences, [], calls, first
        prompt = (part.prompt + "\n\n# Problems found in your previous answer. Fix all of them and answer again\n- " + "\n- ".join(problems)
                  + "\n\n# Your previous answer\n" + json.dumps(out.model_dump(), ensure_ascii=False)[:4000])
    return sentences, problems, calls, first


HEADINGS = {"6.1.5": "Command Descriptions", "6.1.6": "Failure and Alarm Behavior", "6.1.7": "Operation Overview"}


def generate_draft(module: EquipmentModule, client: LLMClient, settings: Settings,
                   progress: Callable[[str, int, list[str]], None] | None = None) -> SpecDraft:
    """Generate sections 6.1.5 to 6.1.7 for ``module``. Every part only reads the module, so parts run in parallel."""
    known = {p.block_path: p for _, p in iter_provenance(module)}
    plan = plan_parts(module, settings)
    jobs = [(number, part) for number, parts in plan.items() for part in parts]
    lock = threading.Lock()

    def one(number: str, part: Part) -> tuple[list[Sentence], list[str], int]:
        try:
            got, problems, calls, _ = run_part(part, module, client, known)
        except ExtractionFailed as exc:
            got, problems, calls = [], [f"model output could not be parsed after {len(exc.attempts)} attempts"], len(exc.attempts)
        if progress:
            with lock:
                progress(f"{number} {part.name}", calls, problems)
        return got, problems, calls

    with ThreadPoolExecutor(max_workers=max(1, settings.max_concurrency)) as pool:
        futures = {(number, part.name): pool.submit(one, number, part) for number, part in jobs}

    sections: list[Section] = []
    flags: list[ReviewFlag] = []
    for number, parts in plan.items():  # assembled in the planned order, whatever order the calls finished in
        sents: list[Sentence] = []
        review = False
        for part in parts:
            got, problems, _ = futures[(number, part.name)].result()
            base = max((s.paragraph for s in sents), default=-1) + 1
            sents += [s.model_copy(update={"paragraph": s.paragraph + base}) for s in got]
            if problems:
                review = True
                flags.append(ReviewFlag(
                    id=f"GEN-{number}-{part.name}", severity="question", category="question", source="code",
                    summary=f"Automated checks on the generated text for {number} ({part.name}) did not all pass",
                    detail="; ".join(problems)[:1500],
                    provenance=[known.get(part.fallback_path, Provenance(block_path=part.fallback_path))],
                    question=f"Please confirm whether the text generated for {number} ({part.name}) matches the configuration."))
        sections.append(Section(heading=HEADINGS[number], number=number, sentences=sents, needs_review=review))
    return SpecDraft(
        module_name=module.metadata.name, generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        model_versions={"generate": settings.model_generate, "logic": settings.model_logic}, sections=sections, flags=flags)
