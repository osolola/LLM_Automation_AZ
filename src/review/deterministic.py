"""Review flags that need no model. They run first and appear in every run."""

from __future__ import annotations

import re
from itertools import combinations

from src.schemas import EquipmentModule, Provenance, ReviewFlag, SpecDraft
from src.verify.prose import verify_prose
from src.verify.semantic import branch_sequence, first_match_stated, labels_in_order

# An equipment module sets its operator message through MSG1 / MSG2 / MSG_TYPE; a phase through P_MSG1 / P_MSG2 / P_MSG_TYPE1 and
# counts every action it runs in P_ACT_IDX. None of those change the process, so an action that only writes them is "message only".
_MSG_TARGETS = ("'^/MSG1.CV'", "'^/MSG2.CV'", "'^/MSG_TYPE.CV'", "'^/P_MSG1.CV'", "'^/P_MSG2.CV'", "'^/P_MSG_TYPE1.CV'", "'^/P_ACT_IDX.CV'")


def is_message_only(expr: str) -> bool:
    stmts = [s.strip() for s in re.sub(r"\(\*.*?\*\)", "", expr, flags=re.DOTALL).split(";") if s.strip()]
    return bool(stmts) and all(s.startswith(_MSG_TARGETS) for s in stmts)


def _actions(cmd):
    return {(s.name, a.id): a for s in cmd.steps for a in s.actions}


def duplicate_actions(m: EquipmentModule) -> list[ReviewFlag]:
    out = []
    for c1, c2 in combinations(m.commands, 2):
        a1, a2 = _actions(c1), _actions(c2)
        same = [k for k in a1.keys() & a2.keys()
                if a1[k].expression == a2[k].expression and a1[k].description == a2[k].description and k[1] != "EXIT"]
        drive = [k for k in same if not is_message_only(a1[k].expression)]
        if not drive:
            continue
        # does anything other than message text differ between the two commands?
        rest1 = {k: (a.description, a.expression, a.confirm_expression, a.delay_expression) for k, a in a1.items() if not is_message_only(a.expression)}
        rest2 = {k: (a.description, a.expression, a.confirm_expression, a.delay_expression) for k, a in a2.items() if not is_message_only(a.expression)}
        only_messages = rest1 == rest2
        paths = [f"{c1.block}/{k[0]}/{k[1]}" for k in sorted(drive)] + [f"{c2.block}/{k[0]}/{k[1]}" for k in sorted(drive)]
        last = max(drive)
        detail = (f"{c1.name} and {c2.name} contain {len(drive)} actions with identical expression and identical description "
                  f"(for example {last[0]}/{last[1]}: {a1[last].description}).")
        if only_messages:
            detail += " Apart from operator message text, the two commands do the same thing."
        out.append(ReviewFlag(
            id=f"DUP-{c1.name}-{c2.name}", severity="question", category="duplicate_actions", source="code",
            summary=f"{c1.name} and {c2.name} issue the same actions: is that intended?",
            detail=detail, provenance=[Provenance(block_path=p) for p in paths],
            question=f"{c1.name} and {c2.name} run the same action(s) with the same expression - confirm whether this is intended "
                     f"or carried over from an earlier configuration."))
    return out


def unused_slots(m: EquipmentModule) -> list[ReviewFlag]:
    conf = [x for x in m.monitors if x.configured]
    if len(conf) == len(m.monitors):
        return []
    return [ReviewFlag(
        id="SLOTS-UNUSED", severity="question", category="unused_slots", source="code",
        summary=f"{len(conf)} of {len(m.monitors)} monitor slots are configured",
        detail="Configured: " + ", ".join(x.slot for x in conf) + ". The other slots are template defaults that no command enables.",
        provenance=[Provenance(block_path="MONITOR")],
        question="Confirm that the unconfigured hold and sentinel monitor slots are intentionally unused for this class.")]


def empty_display(m: EquipmentModule) -> list[ReviewFlag]:
    md = m.metadata
    out = []
    for f in ("primary_control_display", "instrument_area_display", "detail_display"):
        if getattr(md, f) == "":
            out.append(ReviewFlag(
                id=f"EMPTY-{f.upper()}", severity="question", category="empty_display", source="code",
                summary=f"{f} is empty at class level",
                detail="The class defines no value. Class defaults can be overridden per instance, so this may be expected.",
                provenance=[Provenance(block_path="HEADER")],
                question=f"Confirm whether an empty {f} is intended at class level, or whether instances are expected to set it."))
    return out


def unreferenced_commands(m: EquipmentModule) -> list[ReviewFlag]:
    enabled: set[str] = set()
    for c in m.commands:
        for s in c.steps:
            for a in s.actions:
                for blk in re.findall(r"'\^/(COMMAND_\d+)/ENABLED\.CV'\s*:=\s*TRUE", a.expression):
                    if blk != c.block:
                        enabled.add(blk)
    return [ReviewFlag(
        id=f"UNREF-{c.name}", severity="question", category="unreferenced_command", source="code",
        summary=f"No other command enables {c.name}",
        detail=f"No action in another command sets {c.block}/ENABLED to TRUE. Its default is "
               f"{'enabled' if c.enabled_default else 'disabled'}.",
        provenance=[c.provenance],
        question=f"Confirm how {c.name} becomes available to the operator (default setting or another mechanism).")
        for c in m.commands if c.block not in enabled]


def phase_flags(p) -> list[ReviewFlag]:
    """Questions a reviewing engineer should be asked about a phase class, raised by code rules only."""
    out: list[ReviewFlag] = []
    placeholder = "Edit CND_DESC block for Description"
    undescribed = [x for x in p.parameters if not x.description]
    if undescribed:
        out.append(ReviewFlag(
            id="PARAM-NODESC", severity="question", category="empty_display", source="code",
            summary=f"{len(undescribed)} of {len(p.parameters)} phase parameters have no description",
            detail="No description in the export: " + ", ".join(x.name for x in undescribed) + ".",
            provenance=[x.provenance for x in undescribed][:6],
            question="Should these parameters carry a description in the configuration?"))
    unused = [h for h in p.hold_conditions if not h.configured]
    if unused:
        out.append(ReviewFlag(
            id="HOLD-UNUSED", severity="question", category="unused_slots", source="code",
            summary=f"{len(p.hold_conditions) - len(unused)} of {len(p.hold_conditions)} hold conditions are configured",
            detail="Not configured (the condition is the constant FALSE): " + ", ".join(h.slot for h in unused) + ".",
            provenance=[Provenance(block_path="HOLD_CONDITIONS")],
            question="Confirm that the unconfigured hold conditions are intentionally unused for this phase."))
    dummy = [x for x in p.sentinels if x.configured and "#DUMMY#" in (x.monitored + (x.failed_ref or ""))]
    if dummy:
        out.append(ReviewFlag(
            id="SENTINEL-DUMMY", severity="question", category="question", source="code",
            summary="A linked sentinel monitor still points at a placeholder",
            detail=", ".join(x.slot for x in dummy), provenance=[x.provenance for x in dummy],
            question="Should these sentinel links point at a real equipment module?"))
    for lg in p.logics:
        if not lg.steps:
            out.append(ReviewFlag(
                id=f"EMPTY-{lg.name}", severity="question", category="question", source="code",
                summary=f"{lg.name} has no steps", detail="The state logic contains no steps.", provenance=[lg.provenance],
                question=f"Is it intended that {lg.name} does nothing?"))
    if p.hold_conditions and all(h.description == placeholder for h in p.hold_conditions):
        out.append(ReviewFlag(
            id="HOLD-DESC", severity="question", category="empty_display", source="code",
            summary="Every hold condition description is still the template text", detail=placeholder,
            provenance=[Provenance(block_path="HOLD_CONDITIONS")], question="Should the hold conditions be described?"))
    return out


def module_flags(m) -> list[ReviewFlag]:
    if m.kind == "phase":
        return phase_flags(m)
    return duplicate_actions(m) + unused_slots(m) + empty_display(m) + unreferenced_commands(m)


def draft_flags(draft: SpecDraft, m) -> list[ReviewFlag]:
    """Contradictions and omissions found by checking the draft against the extracted module."""
    out: list[ReviewFlag] = []
    for sec in draft.sections:
        for f in verify_prose(sec, m).failures:
            if f.kind in ("prose_token", "prose_number"):
                what = "tag or path" if f.kind == "prose_token" else "number"
                out.append(ReviewFlag(
                    id=f"PROSE-{sec.number}-{len(out) + 1}", severity="discrepancy", category="contradiction", source="code",
                    summary=f"Section {sec.number} uses a {what} ({f.found}) that is not in the extracted configuration",
                    detail=f"Sentence: {f.sentence}", provenance=[Provenance(block_path="HEADER")],
                    question=f"Does {f.found} belong in this sentence? It does not appear in the configuration for this module."))
    if m.kind == "phase":
        return out + _phase_draft_flags(draft, m)
    s6 = next((s for s in draft.sections if s.number == "6.1.6"), None)
    if s6 is not None:
        seq = branch_sequence(s6)
        text = " ".join(s.text for s in s6.sentences)
        if seq != sorted(seq) or not labels_in_order(text, m):
            out.append(ReviewFlag(
                id="ORDER-6.1.6", severity="discrepancy", category="contradiction", source="code",
                summary="Failure branches in 6.1.6 are not described in evaluation order",
                detail=f"Branch numbers cited, in text order: {seq}. The logic evaluates them 1 to {len(m.fail_logic)}.",
                provenance=[Provenance(block_path="MODULE_CLASS/FAIL_EXPRESSION")],
                question="Please confirm the order in which the failure conditions are described against the configuration."))
        if not first_match_stated(text):
            out.append(ReviewFlag(
                id="FIRSTMATCH-6.1.6", severity="omission", category="omission", source="code",
                summary="6.1.6 does not say that evaluation stops at the first matching condition",
                detail="In the configuration only the first matching branch sets the failure value.",
                provenance=[Provenance(block_path="MODULE_CLASS/FAIL_EXPRESSION")],
                question="Should 6.1.6 state that later checks are only reached when all earlier conditions are false?"))
        for a in m.alarms:
            if a.parameter not in text:
                out.append(ReviewFlag(
                    id=f"OMIT-ALARM-{a.parameter}", severity="omission", category="omission", source="code",
                    summary=f"Alarm {a.parameter} is not described in 6.1.6", detail="All alarms in the configuration should be covered.",
                    provenance=[a.provenance], question=f"Should {a.parameter} be described in 6.1.6?"))
    s5 = next((s for s in draft.sections if s.number == "6.1.5"), None)
    if s5 is not None:
        text = " ".join(s.text for s in s5.sentences)
        for c in m.commands:
            if c.name not in text:
                out.append(ReviewFlag(
                    id=f"OMIT-CMD-{c.name}", severity="omission", category="omission", source="code",
                    summary=f"Command {c.name} is not described in 6.1.5", detail="All commands should be covered.",
                    provenance=[c.provenance], question=f"Should {c.name} be described in 6.1.5?"))
    return out


def _phase_draft_flags(draft: SpecDraft, p) -> list[ReviewFlag]:
    """The draft must describe every state logic and say how the failure checks are ordered."""
    out: list[ReviewFlag] = []
    text = {s.number: " ".join(x.text for x in s.sentences) for s in draft.sections}
    for lg in p.logics:
        if not any(lg.name in t for t in text.values()):
            out.append(ReviewFlag(id=f"OMIT-{lg.name}", severity="omission", category="omission", source="code",
                                  summary=f"{lg.name} is not described", detail="All state logics should be covered.",
                                  provenance=[lg.provenance], question=f"Should {lg.name} be described?"))
    fail = text.get("6.1.8", "")
    if p.fail_logic and not first_match_stated(fail):
        out.append(ReviewFlag(id="FIRSTMATCH-6.1.8", severity="omission", category="omission", source="code",
                              summary="The failure section does not say that evaluation stops at the first matching condition",
                              detail="Only the first matching check sets the failure.",
                              provenance=[Provenance(block_path="BATCH_EQUIPMENT_PHASE_CLASS/FAIL_EXPRESSION")],
                              question="Should the section state that later checks are only reached when all earlier ones are false?"))
    return out
