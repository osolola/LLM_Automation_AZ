"""Stage 1: chunks -> EquipmentModule. One chunk per call, transcription only."""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from src.config import Settings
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
from src.extract.snap import Snap, enforce_command_names, snap_module
from src.ingest.splitter import decode_string, string_literals
from src.verify.oracle import build_commands, build_enumeration, build_fail_logic, monitor_enablers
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
    module: EquipmentModule | None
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
    return fail_branches(decode_string(string_literals(store.text(store.by_name("FAIL_EXPRESSION")))[1]))


# ---- the extraction run -----------------------------------------------------------------------------

def extract_module(
    store: ChunkStore,
    client: LLMClient,
    settings: Settings,
    progress: Callable[[SectionStat], None] | None = None,
) -> ExtractionResult:
    """Run every extraction section, in parallel where sections do not depend on each other.

    Dependencies: commands need the enumeration, monitors need the commands. A section that fails all attempts is
    recorded and the run continues. ``progress`` is called (from worker threads, one at a time) as each section ends.
    """
    stats: list[SectionStat] = []
    lock = threading.Lock()
    ent = store.by_name
    em = settings.model_extract
    cmd_entries = sorted((e for e in store.entries if re.fullmatch(r"COMMAND_\d+", e.name)), key=lambda e: e.name)
    emb_entries = [e for e in store.entries if e.role == "sub" and e.keyword == "MODULE_BLOCK"]
    specs = fail_branch_specs(store)  # structure by code, text by the model
    # the order sections are reported in, whatever order they finish in
    order = ["metadata", "enumeration", *(f"command:{e.name}" for e in cmd_entries), "alarms", "monitors", "history",
             *(f"embedded:{e.name}" for e in emb_entries), *(f"fail_logic:{i}" for i in range(1, len(specs) + 1))]

    def run(section: str, schema: type[BaseModel], model: str, prompt_name: str, entry: ChunkEntry, chunk_text: str | None = None, **extra: str):
        stat = SectionStat(section, model)
        prompt = build_prompt(prompt_name, schema, entry.name, chunk_text if chunk_text is not None else store.text(entry), **extra)
        try:
            obj, resp, attempts = complete_validated(client, prompt, model=model, schema=schema, stage=f"extract:{section}")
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

    fail_entry = ent("FAIL_EXPRESSION")
    enum_entry = next(e for e in store.entries if e.keyword == "ENUMERATION_SET")
    monitor_entry = ent("MONITOR_SLOTS") if any(e.name == "MONITOR_SLOTS" for e in store.entries) else ent("MONITOR")
    with ThreadPoolExecutor(max_workers=max(1, settings.max_concurrency)) as pool:
        f_enum = pool.submit(run, "enumeration", EnumerationOut, em, "enumeration", enum_entry)
        f_meta = pool.submit(run, "metadata", ClassMetadata, em, "metadata", ent("HEADER"))
        f_alarms = pool.submit(run, "alarms", AlarmsOut, em, "alarms", ent("ALARMS"))
        f_hist = pool.submit(run, "history", HistoryOut, em, "history", ent("HISTORY"))
        f_emb = [pool.submit(run, f"embedded:{e.name}", EmbeddedOut, em, "embedded", e) for e in emb_entries]
        f_fail = [pool.submit(run, f"fail_logic:{i}", BranchOut, settings.model_logic, "fail_branch", fail_entry, b["text"],
                              ORDER=str(i), TOTAL=str(len(specs)), VIA=json.dumps(b["reached_via"])) for i, b in enumerate(specs, 1)]
        enum_out = f_enum.result()
        enumeration = {e.value: e.name for e in enum_out.entries} if enum_out else {}
        f_cmds = [pool.submit(run, f"command:{e.name}", Command, em, "command", e, ENUMERATION=json.dumps(enumeration)) for e in cmd_entries]
        commands, name_snaps = enforce_command_names([c for c in (f.result() for f in f_cmds) if c], enumeration)  # before the monitors need names
        monitors = run("monitors", MonitorsOut, em, "monitors", monitor_entry, ENABLERS=json.dumps(monitor_enablers(commands)))
        meta, alarms, history = f_meta.result(), f_alarms.result(), f_hist.result()
        embedded: list[EmbeddedModule] = [m for f in f_emb if (o := f.result()) for m in o.embedded_modules]
        fail: list[FailLogicBranch] = []
        for i, (f, b) in enumerate(zip(f_fail, specs), 1):
            o = f.result()
            if o:
                fail.append(FailLogicBranch(order=i, condition=o.condition, fail_value=o.fail_value, failure_text=o.failure_text,
                                            reached_via=b["reached_via"],
                                            provenance=Provenance(block_path=f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    stats.sort(key=lambda x: order.index(x.section) if x.section in order else len(order))
    if not specs:
        stats.append(SectionStat("fail_logic", settings.model_logic, error="no IF branch assigning FAIL found in the source"))

    if meta and enum_out and alarms and monitors and history and specs and len(fail) == len(specs) and commands:
        module = EquipmentModule(metadata=meta, enumeration=enumeration, commands=commands, alarms=alarms.alarms,
                                 monitors=monitors.monitors, history=history.history, embedded_modules=embedded,
                                 fail_logic=fail)
        snaps: list[Snap] = list(name_snaps)
        try:
            enum_src, _ = build_enumeration(store)
            module, more = snap_module(module, build_commands(store, enum_src), build_fail_logic(store))
            snaps += more
        except (KeyError, StopIteration, ValueError, AssertionError):  # a class shaped unlike the one the oracle knows
            pass
        return ExtractionResult(fill_provenance(module, store), stats, snaps)
    return ExtractionResult(None, stats)
