"""Stage 1: chunks -> EquipmentModule. One chunk per call, transcription only."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from src.config import Settings
from src.extract.snap import Snap, snap_module
from src.extract.steps import ActionsOut, TransitionsOut, assemble_command, command_plans
from src.ingest.store import ChunkEntry, ChunkStore
from src.llm.client import LLMClient
from src.llm.retry import ExtractionFailed, complete_validated
from src.schemas import (
    Alarm,
    ClassMetadata,
    Command,
    EmbeddedModule,
    EquipmentModule,
    FailLogicBranch,
    HistorySetting,
    Monitor,
    Provenance,
)
from src.schemas.source import Strict
from src.verify.oracle import (
    build_commands,
    build_enumeration,
    build_fail_logic,
    fail_expression,
    monitor_enablers,
)
from src.verify.stparse import fail_branches

PROMPTS = Path(__file__).parent / "prompts"


class EnumEntry(Strict):
    value: int
    name: str


class EnumerationOut(Strict):
    entries: list[EnumEntry]


class AlarmsOut(Strict):
    alarms: list[Alarm]


class MonitorsOut(Strict):
    monitors: list[Monitor]


class HistoryOut(Strict):
    history: list[HistorySetting]


class EmbeddedOut(Strict):
    embedded_modules: list[EmbeddedModule]


class BranchOut(Strict):
    condition: str
    fail_value: str
    failure_text: str


@dataclass
class SectionStat:
    section: str
    model: str
    attempts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    ok: bool = False
    error: str = ""


@dataclass
class ExtractionResult:
    module: object | None            # an EquipmentModule, or a PhaseClass from phase_runner
    stats: list[SectionStat] = field(default_factory=list)
    snaps: list[Snap] = field(default_factory=list)  # values replaced by the exact source text (audit trail)

    @property
    def ok(self) -> bool:
        return self.module is not None and all(s.ok for s in self.stats)


def render(template: str, **vals: str) -> str:
    common = (PROMPTS / "_common.md").read_text(encoding="utf-8")
    out = template.replace("<<COMMON>>", common)
    for k, v in vals.items():
        out = out.replace(f"<<{k}>>", v)
    return out


def build_prompt(name: str, schema: type[BaseModel], chunk_id: str, chunk: str, **extra: str) -> str:
    """Render ``prompts/<name>.md`` with one chunk (or, for fail logic, one branch's text)."""
    template = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return render(template, CHUNK=chunk, CHUNK_ID=chunk_id, SCHEMA=json.dumps(schema.model_json_schema(), separators=(",", ":")), **extra)


# ---- provenance: line numbers are found by code, never by the model --------------------------------

def _p(store: ChunkStore, p: Provenance, needle: str | None, after: str | None = None) -> Provenance:
    entry = store.resolve(p.block_path)
    if entry is None:
        return p  # verification reports the unresolved path
    lines = store.locate(entry, needle, after) if needle else None
    return Provenance(block_path=p.block_path, chunk_file=entry.file,
                      start_line=lines[0] if lines else entry.start_line, end_line=lines[1] if lines else entry.end_line)


def fill_provenance(m: EquipmentModule, store: ChunkStore) -> EquipmentModule:
    """Return ``m`` with ``chunk_file`` and source line numbers filled in from the chunks."""
    def cmd(c: Command) -> Command:
        steps = []
        for s in c.steps:
            acts = [a.model_copy(update={"provenance": _p(store, a.provenance, f'ACTION NAME="{a.id}"', f'STEP NAME="{s.name}"')}) for a in s.actions]
            steps.append(s.model_copy(update={"actions": acts, "provenance": _p(store, s.provenance, f'STEP NAME="{s.name}"')}))
        trs = [t.model_copy(update={"provenance": _p(store, t.provenance, f'TRANSITION NAME="{t.name}"')}) for t in c.transitions]
        return c.model_copy(update={"steps": steps, "transitions": trs, "provenance": _p(store, c.provenance, None)})

    return m.model_copy(update={
        "metadata": m.metadata.model_copy(update={"provenance": _p(store, m.metadata.provenance, None)}),
        "commands": [cmd(c) for c in m.commands],
        "alarms": [a.model_copy(update={"provenance": _p(store, a.provenance, f'ATTRIBUTE_INSTANCE NAME="{a.parameter}"')}) for a in m.alarms],
        "monitors": [x.model_copy(update={"provenance": _p(store, x.provenance, f'NAME="{x.slot}"')}) for x in m.monitors],
        "history": [h.model_copy(update={"provenance": _p(store, h.provenance, f'ATTRIBUTE_INSTANCE NAME="{h.parameter.split(".")[0]}"')}) for h in m.history],
        "embedded_modules": [e.model_copy(update={"provenance": _p(store, e.provenance, None)}) for e in m.embedded_modules],
        "fail_logic": [f.model_copy(update={"provenance": _p(store, f.provenance, None)}) for f in m.fail_logic],
    })


def fail_branch_specs(store: ChunkStore) -> list[dict]:
    """Code-derived branch structure of FAIL_EXPRESSION: text, enclosing conditions and order of each branch."""
    return fail_branches(fail_expression(store))


# ---- the extraction run -----------------------------------------------------------------------------

def extract_module(
    store: ChunkStore,
    client: LLMClient,
    settings: Settings,
    progress: Callable[[SectionStat], None] | None = None,
) -> ExtractionResult:
    """Read the whole class with many small, independent model calls running together.

    Code splits the work: each command becomes one call per batch of actions plus one for its transitions, the fail logic
    one call per branch, all embedded modules one call. Every call goes into a single pool (biggest first) and the module is
    put together at the end, so total time is about the slowest single call. A call that fails all attempts is recorded and
    the run continues. ``progress`` is called, one at a time, as each section ends.
    """
    stats: list[SectionStat] = []
    lock = threading.Lock()
    ent = store.by_name
    em = settings.model_extract
    effort = settings.reasoning_extract or None
    plans = command_plans(store)
    specs = fail_branch_specs(store)  # structure by code, text by the model
    enum_src, _ = build_enumeration(store)
    enablers = monitor_enablers(build_commands(store, enum_src))  # which commands enable each monitor slot, worked out by code
    emb_entry = next((e for e in store.entries if e.name == "MODULE_BLOCKS"), None)
    monitor_entry = ent("MONITOR_SLOTS") if any(e.name == "MONITOR_SLOTS" for e in store.entries) else ent("MONITOR")
    fail_entry = ent("FAIL_EXPRESSION")
    enum_entry = next(e for e in store.entries if e.keyword == "ENUMERATION_SET")

    def run(section: str, schema: type[BaseModel], model: str, prompt_name: str, entry: ChunkEntry, chunk_text: str | None = None, **extra: str):
        stat = SectionStat(section, model)
        prompt = build_prompt(prompt_name, schema, entry.name, chunk_text if chunk_text is not None else store.text(entry), **extra)
        try:
            obj, resp, attempts = complete_validated(client, prompt, model=model, schema=schema, stage=f"extract:{section}", reasoning_effort=effort)
            stat.attempts, stat.ok = attempts, True
            stat.prompt_tokens, stat.completion_tokens, stat.latency_ms = resp.prompt_tokens, resp.completion_tokens, resp.latency_ms
        except ExtractionFailed as exc:
            stat.attempts, stat.error = len(exc.attempts), str(exc)
            obj = None
        with lock:
            stats.append(stat)
            if progress:
                progress(stat)
        return obj

    # (size, section name, thunk). Submitted largest first so the slowest calls start immediately.
    jobs: list[tuple[int, str, Callable[[], object]]] = [
        (len(store.text(ent("HEADER"))), "metadata", lambda: run("metadata", ClassMetadata, em, "metadata", ent("HEADER"))),
        (len(store.text(enum_entry)), "enumeration", lambda: run("enumeration", EnumerationOut, em, "enumeration", enum_entry)),
        (len(store.text(ent("ALARMS"))), "alarms", lambda: run("alarms", AlarmsOut, em, "alarms", ent("ALARMS"))),
        (len(store.text(ent("HISTORY"))), "history", lambda: run("history", HistoryOut, em, "history", ent("HISTORY"))),
        (len(store.text(monitor_entry)), "monitors", lambda: run("monitors", MonitorsOut, em, "monitors", monitor_entry, ENABLERS=json.dumps(enablers))),
    ]
    if emb_entry is not None:
        jobs.append((len(store.text(emb_entry)), "embedded", lambda: run("embedded", EmbeddedOut, em, "embedded", emb_entry)))
    for i, b in enumerate(specs, 1):
        jobs.append((len(b["text"]), f"fail_logic:{i}", lambda i=i, b=b: run(
            f"fail_logic:{i}", BranchOut, settings.model_logic, "fail_branch", fail_entry, b["text"], ORDER=str(i), TOTAL=str(len(specs)),
            VIA=json.dumps(b["reached_via"]))))
    for pl in plans:
        jobs.append((len(pl.transitions_text), f"transitions:{pl.block}", lambda pl=pl: run(
            f"transitions:{pl.block}", TransitionsOut, em, "transitions", pl.entry, pl.transitions_text, BLOCK=pl.block)))
        for st in pl.steps:
            for ba in st.batches:
                name = f"actions:{pl.block}/{st.name}#{ba.index}"
                jobs.append((len(ba.text), name, lambda pl=pl, st=st, ba=ba, name=name: run(
                    name, ActionsOut, em, "step", pl.entry, ba.text, BLOCK=pl.block, STEP=st.name, BATCH=str(ba.index + 1),
                    BATCHES=str(len(st.batches)), ACTION_IDS=", ".join(ba.action_ids))))
    order = [name for _, name, _ in jobs]
    with ThreadPoolExecutor(max_workers=max(1, settings.max_concurrency)) as pool:
        futures = {name: pool.submit(fn) for _, name, fn in sorted(jobs, key=lambda j: -j[0])}
    got = {name: f.result() for name, f in futures.items()}

    meta, enum_out, alarms, history, monitors = got["metadata"], got["enumeration"], got["alarms"], got["history"], got["monitors"]
    enumeration = {e.value: e.name for e in enum_out.entries} if enum_out else {}
    embedded: list[EmbeddedModule] = got["embedded"].embedded_modules if got.get("embedded") else []
    commands: list[Command] = []
    for pl in plans:
        trans = got[f"transitions:{pl.block}"]
        batches = {(st.name, ba.index): got[f"actions:{pl.block}/{st.name}#{ba.index}"] for st in pl.steps for ba in st.batches}
        if trans is not None and all(v is not None for v in batches.values()):
            commands.append(assemble_command(pl, enumeration, batches, trans))
    fail: list[FailLogicBranch] = []
    for i, b in enumerate(specs, 1):
        o = got[f"fail_logic:{i}"]
        if o:
            fail.append(FailLogicBranch(order=i, condition=o.condition, fail_value=o.fail_value, failure_text=o.failure_text,
                                        reached_via=b["reached_via"], provenance=Provenance(block_path=f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    stats.sort(key=lambda x: order.index(x.section) if x.section in order else len(order))
    if not specs:
        stats.append(SectionStat("fail_logic", settings.model_logic, error="no IF branch assigning FAIL found in the source"))

    complete = (meta and enum_out and alarms and monitors and history and specs and len(fail) == len(specs)
                and plans and len(commands) == len(plans) and (emb_entry is None or got.get("embedded")))
    if complete:
        module = EquipmentModule(metadata=meta, enumeration=enumeration, commands=commands, alarms=alarms.alarms,
                                 monitors=monitors.monitors, history=history.history, embedded_modules=embedded, fail_logic=fail)
        snaps: list[Snap] = []
        try:
            module, snaps = snap_module(module, build_commands(store, enum_src), build_fail_logic(store))
        except (KeyError, StopIteration, ValueError, AssertionError):  # a class shaped unlike the one the oracle knows
            pass
        return ExtractionResult(fill_provenance(module, store), stats, snaps)
    return ExtractionResult(None, stats)


def planned_em_sections(store: ChunkStore) -> int:
    """How many model calls an equipment module takes, for the progress line."""
    plans = command_plans(store)
    n = 5 + len(fail_branch_specs(store)) + (1 if any(e.name == "MODULE_BLOCKS" for e in store.entries) else 0)
    return n + sum(1 + sum(len(st.batches) for st in pl.steps) for pl in plans)
