"""Chunks -> PhaseClass, read by a model. The phase twin of ``runner.extract_module``.

Same method: code splits the work into small independent pieces (a header, the parameters, one call per batch of actions of
each state logic, one per logic's transitions, one per failure branch, the hold conditions, the sentinel links), a pool runs
them all at once, and code assembles the result, snaps near-copies back to the exact source text and fills in line numbers.
The model only transcribes; names, descriptions and structure that code can read are set by code. The code reader
(``verify.oracle_phase``) is what the result is verified against.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from src.config import Settings
from src.extract.runner import ExtractionResult, SectionStat, _p, build_prompt
import difflib

from src.extract.snap import _COMMENT, THRESHOLD, Snap, _same, _snap, _unescape, snap_branches, snap_commands
from src.verify.verbatim import collapse
from src.extract.steps import ActionsOut, assemble_steps, logic_plans
from src.ingest.sfc import read_sfc
from src.ingest.splitter import read_props, split_blocks
from src.ingest.store import ChunkEntry, ChunkStore
from src.llm.client import LLMClient
from src.llm.retry import ExtractionFailed, complete_validated
from src.schemas import Alarm, Command, FailLogicBranch, HistorySetting, PhaseClass, Provenance, Transition
from src.schemas.phase import HoldCondition, PhaseMetadata, PhaseParameter, SentinelLink, SfcLogic
from src.schemas.source import Strict
from src.verify.oracle import fail_expression
from src.verify.oracle_phase import LOGIC_ORDER, build_fail_logic, build_phase_references
from src.verify.stparse import PHASE_DIALECT, fail_branches


class ParametersOut(Strict):
    parameters: list[PhaseParameter]


class LogicTransitionsOut(Strict):
    transitions: list[Transition]


class HoldConditionsOut(Strict):
    hold_conditions: list[HoldCondition]


class SentinelsOut(Strict):
    sentinels: list[SentinelLink]


class BranchOut(Strict):
    condition: str
    fail_value: str
    failure_text: str


class AlarmsOut(Strict):
    alarms: list[Alarm]


class HistoryOut(Strict):
    history: list[HistorySetting]


def _has(store: ChunkStore, name: str) -> bool:
    return any(e.name == name for e in store.entries)


def fill_phase_provenance(p: PhaseClass, store: ChunkStore) -> PhaseClass:
    """Line numbers and chunk files are found by code, never by the model."""
    def logic(lg: SfcLogic) -> SfcLogic:
        steps = []
        for s in lg.steps:
            acts = [a.model_copy(update={"provenance": _p(store, a.provenance, f'ACTION NAME="{a.id}"', f'STEP NAME="{s.name}"')}) for a in s.actions]
            steps.append(s.model_copy(update={"actions": acts, "provenance": _p(store, s.provenance, f'STEP NAME="{s.name}"')}))
        trs = [t.model_copy(update={"provenance": _p(store, t.provenance, f'TRANSITION NAME="{t.name}"')}) for t in lg.transitions]
        return lg.model_copy(update={"steps": steps, "transitions": trs, "provenance": _p(store, lg.provenance, None)})

    return p.model_copy(update={
        "metadata": p.metadata.model_copy(update={"provenance": _p(store, p.metadata.provenance, None)}),
        "parameters": [x.model_copy(update={"provenance": _p(store, x.provenance, f'BATCH_PHASE_PARAMETER NAME="{x.name}"')}) for x in p.parameters],
        "logics": [logic(lg) for lg in p.logics],
        "fail_logic": [f.model_copy(update={"provenance": _p(store, f.provenance, None)}) for f in p.fail_logic],
        "hold_conditions": [h.model_copy(update={"provenance": _p(store, h.provenance, f'NAME="{h.slot.replace("_", "")}/T_EXPRESSION"')}) for h in p.hold_conditions],
        "sentinels": [x.model_copy(update={"provenance": _p(store, x.provenance, f'NAME="FAIL_MONITOR/SENTINEL_ENG/SM_DESC_{x.slot[3:]}"')}) for x in p.sentinels],
        "phase_references": [r.model_copy(update={"provenance": r.provenance}) for r in p.phase_references],
        "alarms": [a.model_copy(update={"provenance": _p(store, a.provenance, f'ATTRIBUTE_INSTANCE NAME="{a.parameter}"')}) for a in p.alarms],
        "history": [h.model_copy(update={"provenance": _p(store, h.provenance, f'ATTRIBUTE_INSTANCE NAME="{h.parameter.split(".")[0]}"')}) for h in p.history],
    })


MAX_REASKS = 2


def _plausible(model: str | None, source: str | None) -> bool:
    """True when a model value is the source value or a near-copy of it (what snapping can repair)."""
    if model is None or source is None:
        return True
    if _same(model, source, False) or _same(_unescape(model), source, False):
        return True
    a, b = collapse(_COMMENT.sub("", _unescape(model))), collapse(_COMMENT.sub("", source))
    return a == b or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= THRESHOLD


def extract_phase(store: ChunkStore, client: LLMClient, settings: Settings, progress: Callable[[SectionStat], None] | None = None) -> ExtractionResult:
    """Read a phase class with many small model calls running together; see the module docstring."""
    stats: list[SectionStat] = []
    lock = threading.Lock()
    ent = store.by_name
    em = settings.model_extract
    effort = settings.reasoning_extract or None
    plans = logic_plans(store)
    specs = fail_branches(fail_expression(store), PHASE_DIALECT)
    fail_entry = ent("FAIL_EXPRESSION")
    try:
        from src.verify.oracle_phase import build_logics as _src_logics
        source_logics = {lg.name: lg for lg in _src_logics(store)}
    except (KeyError, StopIteration, ValueError, AssertionError):
        source_logics = {}

    def check_actions(block: str, step: str):
        def check(out: BaseModel) -> str:
            ss = next((x for x in source_logics[block].steps if x.name == step), None) if block in source_logics else None
            if ss is None:
                return ""
            src = {a.id: a for a in ss.actions}
            bad = [f"action {a.id}: {f} is {getattr(a, f)!r} but the source has {getattr(src[a.id], f)!r}" for a in out.actions if a.id in src
                   for f in ("expression", "description", "qualifier", "confirm_expression", "delay_expression")
                   if (getattr(a, f) is None) != (getattr(src[a.id], f) is None) and f.endswith("_expression")
                   or not _plausible(getattr(a, f), getattr(src[a.id], f))]
            return "; ".join(bad[:5])
        return check

    def check_transitions(block: str):
        def check(out: BaseModel) -> str:
            if block not in source_logics:
                return ""
            src = {t.name: t for t in source_logics[block].transitions}
            bad = [f"transition {t.name}: {f} is {getattr(t, f)!r}, which is not in the source" for t in out.transitions if t.name in src
                   for f in ("expression", "description") if not _plausible(getattr(t, f), getattr(src[t.name], f))]
            return "; ".join(bad[:5])
        return check

    def run(section: str, schema: type[BaseModel], model: str, prompt_name: str, entry: ChunkEntry, chunk_text: str | None = None,
            check: Callable[[BaseModel], str] | None = None, **extra: str):
        stat = SectionStat(section, model)
        base = build_prompt(prompt_name, schema, entry.name, chunk_text if chunk_text is not None else store.text(entry), **extra)
        prompt, obj = base, None
        for round_ in range(1 + (MAX_REASKS if check else 0)):
            try:
                obj, resp, attempts = complete_validated(client, prompt, model=model, schema=schema, stage=f"extract:{section}", reasoning_effort=effort)
                stat.attempts += attempts
                stat.ok = True
                stat.prompt_tokens += resp.prompt_tokens
                stat.completion_tokens += resp.completion_tokens
                stat.latency_ms += resp.latency_ms
            except ExtractionFailed as exc:
                stat.attempts += len(exc.attempts)
                stat.ok, stat.error, obj = False, str(exc), None
                break
            problem = check(obj) if check else ""
            if not problem:
                break
            # an answer that cannot be the source text (a placeholder such as ^^, say): ask again and say what was wrong
            prompt = f"{base}\n\n# Your previous answer was rejected\n{problem}\nCopy each value exactly from the source text above. Return corrected JSON only."
        with lock:
            stats.append(stat)
            if progress:
                progress(stat)
        return obj

    jobs: list[tuple[int, str, Callable[[], object]]] = [
        (len(store.text(ent("HEADER"))), "metadata", lambda: run("metadata", PhaseMetadata, em, "phase_metadata", ent("HEADER"))),
        (len(store.text(ent("PHASE_PARAMETERS"))), "parameters", lambda: run("parameters", ParametersOut, em, "phase_parameters", ent("PHASE_PARAMETERS"))),
    ]
    if _has(store, "HOLD_CONDITIONS"):
        jobs.append((len(store.text(ent("HOLD_CONDITIONS"))), "hold_conditions",
                     lambda: run("hold_conditions", HoldConditionsOut, em, "hold_conditions", ent("HOLD_CONDITIONS"))))
    if _has(store, "SENTINELS"):
        jobs.append((len(store.text(ent("SENTINELS"))), "sentinels", lambda: run("sentinels", SentinelsOut, em, "sentinels", ent("SENTINELS"))))
    if _has(store, "ALARMS"):
        jobs.append((len(store.text(ent("ALARMS"))), "alarms", lambda: run("alarms", AlarmsOut, em, "alarms", ent("ALARMS"))))
    if _has(store, "HISTORY"):
        jobs.append((len(store.text(ent("HISTORY"))), "history", lambda: run("history", HistoryOut, em, "history", ent("HISTORY"))))
    for i, b in enumerate(specs, 1):
        jobs.append((len(b["text"]), f"fail_logic:{i}", lambda i=i, b=b: run(
            f"fail_logic:{i}", BranchOut, settings.model_logic, "phase_fail_branch", fail_entry, b["text"], ORDER=str(i), TOTAL=str(len(specs)),
            VIA=json.dumps(b["reached_via"]))))
    for pl in plans:
        jobs.append((len(pl.transitions_text), f"transitions:{pl.block}", lambda pl=pl: run(
            f"transitions:{pl.block}", LogicTransitionsOut, em, "logic_transitions", pl.entry, pl.transitions_text, check=check_transitions(pl.block), BLOCK=pl.block)))
        for st in pl.steps:
            for ba in st.batches:
                name = f"actions:{pl.block}/{st.name}#{ba.index}"
                jobs.append((len(ba.text), name, lambda pl=pl, st=st, ba=ba, name=name: run(
                    name, ActionsOut, em, "step", pl.entry, ba.text, check=check_actions(pl.block, st.name), BLOCK=pl.block, STEP=st.name, BATCH=str(ba.index + 1),
                    BATCHES=str(len(st.batches)), ACTION_IDS=", ".join(ba.action_ids))))
    order = [name for _, name, _ in jobs]
    with ThreadPoolExecutor(max_workers=max(1, settings.max_concurrency)) as pool:
        futures = {name: pool.submit(fn) for _, name, fn in sorted(jobs, key=lambda j: -j[0])}
    got = {name: f.result() for name, f in futures.items()}

    logics: list[SfcLogic] = []
    for pl in plans:
        trans = got[f"transitions:{pl.block}"]
        batches = {(st.name, ba.index): got[f"actions:{pl.block}/{st.name}#{ba.index}"] for st in pl.steps for ba in st.batches}
        if trans is not None and all(v is not None for v in batches.values()):
            src = read_sfc(store, pl.entry)
            fb = split_blocks(src.text)[0]
            logics.append(SfcLogic(name=pl.block, description=read_props(fb, src.text).get("DESCRIPTION", ""), definition=fb.attrs.get("DEFINITION", ""),
                                   steps=assemble_steps(pl, batches), transitions=trans.transitions, provenance=Provenance(block_path=pl.block)))
    fail: list[FailLogicBranch] = []
    for i, b in enumerate(specs, 1):
        o = got[f"fail_logic:{i}"]
        if o:
            fail.append(FailLogicBranch(order=i, condition=o.condition, fail_value=o.fail_value, failure_text=o.failure_text, reached_via=b["reached_via"],
                                        provenance=Provenance(block_path=f"BATCH_EQUIPMENT_PHASE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    stats.sort(key=lambda x: order.index(x.section) if x.section in order else len(order))
    if not specs:
        stats.append(SectionStat("fail_logic", settings.model_logic, error="no IF branch assigning FAIL_INDEX found in the source"))

    meta, params = got["metadata"], got["parameters"]
    wanted = [n for n in ("hold_conditions", "sentinels", "alarms", "history") if n in got]
    complete = (meta and params and specs and len(fail) == len(specs) and plans and len(logics) == len(plans)
                and all(got[n] is not None for n in wanted))
    if not complete:
        return ExtractionResult(None, stats)
    ordered = sorted(logics, key=lambda lg: LOGIC_ORDER.index(lg.name) if lg.name in LOGIC_ORDER else len(LOGIC_ORDER))
    phase = PhaseClass(metadata=meta, parameters=params.parameters, logics=ordered, fail_logic=fail,
                       hold_conditions=got["hold_conditions"].hold_conditions if got.get("hold_conditions") else [],
                       sentinels=got["sentinels"].sentinels if got.get("sentinels") else [], phase_references=build_phase_references(ordered),
                       alarms=got["alarms"].alarms if got.get("alarms") else [], history=got["history"].history if got.get("history") else [])
    snaps = []
    try:
        from src.verify.oracle_phase import build_logics as build_source_logics
        as_cmds = [Command(name=lg.name, block=lg.name, enum_value=0, enabled_default=True, steps=lg.steps, transitions=lg.transitions, provenance=lg.provenance)
                   for lg in phase.logics]
        src_cmds = [Command(name=lg.name, block=lg.name, enum_value=0, enabled_default=True, steps=lg.steps, transitions=lg.transitions, provenance=lg.provenance)
                    for lg in build_source_logics(store)]
        snapped, s1 = snap_commands(as_cmds, src_cmds)
        by = {c.block: c for c in snapped}
        phase = phase.model_copy(update={"logics": [lg.model_copy(update={"steps": by[lg.name].steps, "transitions": by[lg.name].transitions}) for lg in phase.logics]})
        br, s2 = snap_branches(phase.fail_logic, build_fail_logic(store))
        phase = phase.model_copy(update={"fail_logic": br})
        snaps = s1 + s2
        from src.verify.oracle_phase import build_hold_conditions, build_sentinels
        sh = {h.slot: h for h in build_hold_conditions(store)}
        hs = []
        for i, h in enumerate(phase.hold_conditions):
            r = sh.get(h.slot)
            hs.append(h if r is None else h.model_copy(update={
                "description": _snap(f"hold_conditions[{i}].description", h.description, r.description, False, snaps, THRESHOLD),
                "expression": _snap(f"hold_conditions[{i}].expression", h.expression, r.expression, False, snaps, THRESHOLD) or ""}))
        ss_ = {x.slot: x for x in build_sentinels(store)}
        ses = []
        for i, x in enumerate(phase.sentinels):
            r = ss_.get(x.slot)
            ses.append(x if r is None else x.model_copy(update={
                f: _snap(f"sentinels[{i}].{f}", getattr(x, f), getattr(r, f), False, snaps, THRESHOLD) or "" for f in ("monitored", "condition_ref")}))
        phase = phase.model_copy(update={"hold_conditions": hs, "sentinels": ses})
    except (KeyError, StopIteration, ValueError, AssertionError):
        pass
    return ExtractionResult(fill_phase_provenance(phase, store), stats, snaps)



def planned_sections(store: ChunkStore) -> int:
    """How many model calls a phase class takes, for the progress line."""
    n = 2 + sum(1 for x in ("HOLD_CONDITIONS", "SENTINELS", "ALARMS", "HISTORY") if _has(store, x))
    n += len(fail_branches(fail_expression(store), PHASE_DIALECT))
    return n + sum(1 + sum(len(st.batches) for st in pl.steps) for pl in logic_plans(store))
