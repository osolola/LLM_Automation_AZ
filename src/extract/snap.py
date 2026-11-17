"""Snap near-copies to the exact source text.

Models transcribe well but not perfectly: they shorten long ``=====`` comment banners, drop a trailing space or
change a character. Where a model value is a near-copy of the source value for the same field of the same
action, step, transition or branch, the source value is substituted by code and the change is logged (so the source
text always wins and snapping can never introduce a value that is not in the source). Values that are not close
(a different value, a missing one) are left alone so verification still fails on them.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass

from src.schemas import Action, Command, EquipmentModule, FailLogicBranch, Step, Transition
from src.verify.verbatim import collapse, norm

THRESHOLD = 0.95  # similarity of the CODE (comments removed) above which a near-copy is snapped
_COMMENT = re.compile(r"\(\*.*?(?:\*\)|\)\*|\Z)", re.DOTALL)  # tolerant: models sometimes write the closer as )* or forget it


@dataclass(frozen=True)
class Snap:
    path: str
    model_value: str
    source_value: str
    ratio: float

    def to_dict(self) -> dict:
        return asdict(self)


def _same(a: str, b: str, flat: bool) -> bool:
    """Equal in the sense the verifier accepts (also accepting the FHX-escaped spelling)."""
    f = collapse if flat else norm
    return f(a) == f(b) or f(a) == f(b.replace('"', '""')) or f(a.replace('""', '"')) == f(b)


def _unescape(v: str) -> str:
    """Undo a model's double escaping of JSON: literal backslash-n, backslash-quote and backslash-t that should be a newline, a quote and a tab."""
    return v.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")


def _snap(path: str, model: str | None, source: str | None, flat: bool, out: list[Snap], threshold: float) -> str | None:
    if model is None or source is None or _same(model, source, flat):
        return model
    original = model
    if "\\" in model and _unescape(model) != model:
        model = _unescape(model)                          # a double-escaping slip: compare (and snap) the value it was meant to be
        if _same(model, source, flat):
            out.append(Snap(path, original, source, 1.0))  # only the escaping was wrong: undoing it gives exactly the source text
            return source
    # Comments are not logic: differences confined to (* ... *) comments (a shortened banner, say) are snapped outright.
    # Anything else must be a near-copy of the code (whitespace collapsed) to be snapped.
    a, b = collapse(_COMMENT.sub("", model)), collapse(_COMMENT.sub("", source))
    ratio = 1.0 if a == b else difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    if ratio >= threshold:
        out.append(Snap(path, original, source, round(ratio, 4)))
        return source
    return original


def enforce_command_names(cmds: list[Command], enumeration: dict[int, str]) -> tuple[list[Command], list[Snap]]:
    """A command's name is the enumeration name for its number, so set it from the table instead of trusting the model.

    Models sometimes write a description or the block name instead. Both inputs (the number and the table) are
    themselves verified against the source, so this derives the name rather than guessing it. Changes are logged.
    """
    out: list[Command] = []
    snaps: list[Snap] = []
    for i, c in enumerate(cmds):
        want = enumeration.get(c.enum_value)
        if want is not None and c.name != want:
            snaps.append(Snap(f"commands[{i}].name", c.name, want, 0.0))
            c = c.model_copy(update={"name": want})
        out.append(c)
    return out, snaps


def snap_commands(cmds: list[Command], source: list[Command], threshold: float = THRESHOLD) -> tuple[list[Command], list[Snap]]:
    snaps: list[Snap] = []
    src = {c.block: c for c in source}
    out: list[Command] = []
    for ci, c in enumerate(cmds):
        s = src.get(c.block)
        if s is None:
            out.append(c)
            continue
        sst = {x.name: x for x in s.steps}
        steps = []
        for si, st in enumerate(c.steps):
            ss = sst.get(st.name)
            if ss is None:
                steps.append(st)
                continue
            sac = {a.id: a for a in ss.actions}
            acts = []
            for ai, a in enumerate(st.actions):
                sa = sac.get(a.id)
                if sa is None:
                    acts.append(a)
                    continue
                base = f"commands[{ci}].steps[{si}].actions[{ai}]"
                acts.append(Action(
                    id=a.id, provenance=a.provenance,
                    description=_snap(f"{base}.description", a.description, sa.description, False, snaps, threshold) or "",
                    qualifier=_snap(f"{base}.qualifier", a.qualifier, sa.qualifier, False, snaps, threshold) or "",
                    expression=_snap(f"{base}.expression", a.expression, sa.expression, False, snaps, threshold) or "",
                    confirm_expression=_snap(f"{base}.confirm_expression", a.confirm_expression, sa.confirm_expression, False, snaps, threshold),
                    delay_expression=_snap(f"{base}.delay_expression", a.delay_expression, sa.delay_expression, False, snaps, threshold)))
            steps.append(Step(name=st.name, is_initial=st.is_initial, provenance=st.provenance, actions=acts,
                              description=_snap(f"commands[{ci}].steps[{si}].description", st.description, ss.description, False, snaps, threshold) or ""))
        str_ = {t.name: t for t in s.transitions}
        trs = []
        for ti, t in enumerate(c.transitions):
            stt = str_.get(t.name)
            if stt is None:
                trs.append(t)
                continue
            base = f"commands[{ci}].transitions[{ti}]"
            trs.append(Transition(name=t.name, provenance=t.provenance,
                                  description=_snap(f"{base}.description", t.description, stt.description, False, snaps, threshold) or "",
                                  expression=_snap(f"{base}.expression", t.expression, stt.expression, False, snaps, threshold) or ""))
        out.append(c.model_copy(update={"steps": steps, "transitions": trs}))
    return out, snaps


def snap_branches(br: list[FailLogicBranch], source: list[FailLogicBranch], threshold: float = THRESHOLD
                  ) -> tuple[list[FailLogicBranch], list[Snap]]:
    snaps: list[Snap] = []
    src = {b.order: b for b in source}
    out = []
    for i, b in enumerate(br):
        s = src.get(b.order)
        if s is None:
            out.append(b)
            continue
        base = f"fail_logic[{i}]"
        out.append(b.model_copy(update={
            "condition": _snap(f"{base}.condition", b.condition, s.condition, True, snaps, threshold) or "",
            "fail_value": _snap(f"{base}.fail_value", b.fail_value, s.fail_value, True, snaps, threshold) or "",
            "failure_text": _snap(f"{base}.failure_text", b.failure_text, s.failure_text, True, snaps, threshold) or ""}))
    return out, snaps


def snap_module(m: EquipmentModule, source_commands: list[Command], source_branches: list[FailLogicBranch],
                threshold: float = THRESHOLD) -> tuple[EquipmentModule, list[Snap]]:
    """Snap the commands and fail-logic branches of ``m`` to the source values. Returns the module and an audit list."""
    cmds, s1 = snap_commands(m.commands, source_commands, threshold)
    br, s2 = snap_branches(m.fail_logic, source_branches, threshold)
    return m.model_copy(update={"commands": cmds, "fail_logic": br}), s1 + s2
