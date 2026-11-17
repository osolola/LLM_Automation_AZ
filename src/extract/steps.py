"""Break a command into small independent pieces for the model, and put the pieces back together.

The step list, which step is the initial one and the block text of each step and of the transitions are all read by
code. A model then transcribes one step at a time, so a command with 15 actions in one step is one small call, not part
of one huge one. Names and flags that follow mechanically from the source are set by code, never asked of the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.ingest.sfc import read_sfc
from src.ingest.splitter import children, read_props
from src.ingest.store import ChunkEntry, ChunkStore
from src.schemas import Action, Command, Provenance, Step, Transition
from src.schemas.source import Strict

BATCH_CHARS = 4500   # actions are grouped into model calls of at most about this many characters of source


class TransitionsOut(Strict):
    enabled_default: bool
    transitions: list[Transition]


class ActionsOut(Strict):
    actions: list[Action]


@dataclass(frozen=True)
class Batch:
    index: int
    action_ids: list[str]
    text: str          # the ACTION blocks, exactly as in the chunk


@dataclass(frozen=True)
class StepPlan:
    name: str
    description: str   # read by code
    initial: bool      # read by code
    batches: list[Batch]


@dataclass(frozen=True)
class CommandPlan:
    block: str
    value: int
    entry: ChunkEntry
    steps: list[StepPlan]
    transitions_text: str   # the ENABLED attribute instance followed by every TRANSITION block


def _step_plan(step, text: str, initial: str) -> StepPlan:
    acts = [a for a in children(step, text) if a.keyword == "ACTION"]
    batches: list[Batch] = []
    cur: list = []
    for a in acts:
        if cur and sum(len(x.raw) for x in cur) + len(a.raw) > BATCH_CHARS:
            batches.append(Batch(len(batches), [x.name for x in cur], "\n".join(x.raw for x in cur)))
            cur = []
        cur.append(a)
    if cur:
        batches.append(Batch(len(batches), [x.name for x in cur], "\n".join(x.raw for x in cur)))
    return StepPlan(step.name, read_props(step, text).get("DESCRIPTION", ""), step.name == initial, batches)


def command_plans(store: ChunkStore) -> list[CommandPlan]:
    """One plan per COMMAND_nnnnn chunk, in command order."""
    plans: list[CommandPlan] = []
    for e in sorted((e for e in store.entries if re.fullmatch(r"COMMAND_\d+", e.name)), key=lambda e: e.name):
        src = read_sfc(store, e)
        steps = [_step_plan(k, src.text, src.initial_step) for k in src.steps]
        trans = "\n".join([src.enabled_raw, *(k.raw for k in src.transitions)]).strip()
        plans.append(CommandPlan(e.name, int(e.name.split("_")[1]), e, steps, trans))
    return plans


def logic_plans(store: ChunkStore) -> list[CommandPlan]:
    """One plan per phase state logic (RUN_LOGIC, HOLD_LOGIC, ...) that has an SFC, in the order the report shows them."""
    from src.verify.oracle_phase import LOGIC_ORDER

    plans: list[CommandPlan] = []
    for name in LOGIC_ORDER:
        entry = next((e for e in store.entries if e.name == name), None)
        src = read_sfc(store, entry) if entry is not None else None
        if src is None:
            continue
        steps = [_step_plan(k, src.text, src.initial_step) for k in src.steps]
        plans.append(CommandPlan(name, 0, entry, steps, "\n".join(k.raw for k in src.transitions).strip()))
    return plans


def assemble_steps(plan: CommandPlan, batches: dict[tuple[str, int], ActionsOut]) -> list[Step]:
    """Steps with their actions, in source order. Names, descriptions and the initial flag come from code; the actions are the model's."""
    return [Step(name=s.name, description=s.description, is_initial=s.initial,
                 actions=[a for b in s.batches for a in batches[(s.name, b.index)].actions],
                 provenance=Provenance(block_path=f"{plan.block}/{s.name}")) for s in plan.steps]


def assemble_command(plan: CommandPlan, enumeration: dict[int, str], batches: dict[tuple[str, int], ActionsOut], trans: TransitionsOut) -> Command:
    """Build the Command. Name, step names, descriptions, initial flag and order come from code; actions and transitions are the model's transcription."""
    return Command(name=enumeration.get(plan.value, plan.block), block=plan.block, enum_value=plan.value,
                   enabled_default=trans.enabled_default, steps=assemble_steps(plan, batches), transitions=trans.transitions,
                   provenance=Provenance(block_path=plan.block))
