"""The explanation (6.1.5 to 6.1.7), written by code from the verified EquipmentModule.

Fixed sentence templates filled with values from the data, so the same data always gives byte-identical text, every
sentence carries the provenance of the object it describes, and no model is involved. A model-written version still
exists in ``runner.py`` (``GENAI_LLM_PROSE=1``) for experiments.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime

from src.review.deterministic import is_message_only
from src.schemas import Command, EquipmentModule, Provenance, Section, Sentence, SpecDraft
from src.verify.provenance import iter_provenance
from src.verify.stparse import If, parse_st

__all__ = ["action_bullets", "is_message_only", "iter_provenance", "template_draft", "template_phase_draft"]

_ASSIGN = re.compile(r"^(?P<lhs>'[^']+'|[A-Za-z_][\w.]*)\s*:=\s*(?P<rhs>.+)$", re.DOTALL)
_STRING = re.compile(r'^"((?:[^"]|"")*)"$')
_SLOT = re.compile(r"^'(\^/MONITOR/(?:HM|SM)_)(\d\d)(\.CV)'$")
_MSG = ("'^/MSG1.CV'", "'^/MSG2.CV'", "'^/MSG_TYPE.CV'")
# a phase words its operator message the same way, through different tags
_MSG_ALIAS = {"'^/P_MSG1.CV'": "'^/MSG1.CV'", "'^/P_MSG2.CV'": "'^/MSG2.CV'", "'^/P_MSG_TYPE1.CV'": "'^/MSG_TYPE.CV'"}
_COUNTER = "'^/P_ACT_IDX.CV'"


def _c(s: str) -> str:
    """Collapse whitespace so a multi-line condition reads on one line."""
    return re.sub(r"\s+", " ", s).strip()


def _end(s: str) -> str:
    s = s.rstrip()
    return s if s[-1:] in ".!?" else s + "."


def _statements(expr: str) -> list | None:
    """Parse an action expression; ``None`` if the Structured Text is shaped in a way the small parser does not handle."""
    try:
        return parse_st(expr)
    except (IndexError, ValueError):
        return None


def _assignment(stmt: str) -> tuple[str, str] | None:
    m = _ASSIGN.match(stmt.strip())
    return (m.group("lhs"), _c(m.group("rhs"))) if m else None


def _group_slot_runs(assigns: list[tuple[str, str]]) -> list[str]:
    """Writes of the same constant to consecutive monitor slots (HM_02 ... HM_16) read as one range."""
    out: list[str] = []
    i = 0
    while i < len(assigns):
        lhs, rhs = assigns[i]
        m = _SLOT.match(lhs)
        j = i
        if m and rhs in ("TRUE", "FALSE"):
            while j + 1 < len(assigns):
                n = _SLOT.match(assigns[j + 1][0])
                if not (n and n.group(1) == m.group(1) and assigns[j + 1][1] == rhs and int(n.group(2)) == int(_SLOT.match(assigns[j][0]).group(2)) + 1):
                    break
                j += 1
        if j - i >= 2:
            out.append(f"Writes {rhs} to {lhs} through {assigns[j][0]}.")
        else:
            out += [f"Writes {a} := {b}." for a, b in assigns[i:j + 1]]
        i = j + 1
    return out


def _block_text(stmts: list) -> str:
    parts = []
    for s in stmts:
        if isinstance(s, If):
            parts.append(f"runs the nested check IF {s.condition}")
        else:
            a = _assignment(s)
            if a:
                parts.append(f"writes {a[0]} := {a[1]}")
    return "; ".join(parts) if parts else "does nothing"


def _message_bullet(assigns: dict[str, str]) -> str | None:
    msg1 = assigns.get("'^/MSG1.CV'")
    if msg1 is None:
        return None
    m = _STRING.match(msg1)
    if m is None:
        return f"Sets the operator message from {msg1}."
    text = m.group(1).replace('""', '"')
    if text == "":
        return "Clears the operator messages."
    kind = assigns.get("'^/MSG_TYPE.CV'")
    return f'Shows the operator message "{text}"' + (f" with type {kind}." if kind else ".")


def action_bullets(a) -> list[str]:
    """What an action does, as short bullets (one per effect)."""
    stmts = _statements(a.expression)
    if stmts is None:
        return [f"Runs logic that is shown in full in the table: {_c(a.expression)[:200]}."]
    msg: dict[str, str] = {}
    plain: list[tuple[str, str]] = []
    out: list[str] = []
    counted = False
    for s in stmts:
        if isinstance(s, If):
            out.append(_end(f"If {s.condition}, then {_block_text(s.then)}" + (f"; otherwise {_block_text(s.otherwise)}" if s.otherwise else "")))
            continue
        asg = _assignment(s)
        if asg is None:
            continue
        asg = (_MSG_ALIAS.get(asg[0], asg[0]), asg[1])
        if asg[0] in _MSG:
            msg[asg[0]] = asg[1]
        elif asg == (_COUNTER, f"{_COUNTER} + 1"):
            counted = True
        else:
            plain.append(asg)
    head = ([f"Adds 1 to the action counter {_COUNTER}."] if counted else []) + [b for b in [_message_bullet(msg)] if b]
    return head + _group_slot_runs(plain) + out


def _sfc_sentences(S, steps, transitions) -> list[Sentence]:
    """What every step, action and transition of one SFC says. ``S(text, provenance)`` builds a sentence."""
    out: list[Sentence] = []
    for st in steps:
        out.append(S(f"Step {st.name} ({st.description}){' is the initial step' if st.is_initial else ''}", st.provenance))
        for a in st.actions:
            label = f"Action {a.id} ({a.description})"
            effects = action_bullets(a)
            for k, e in enumerate(effects):
                out.append(S(f"{label} {e[0].lower() + e[1:]}" if k == 0 else e, a.provenance))
            if not effects:
                out.append(S(f"{label} has no effects of its own", a.provenance))
            if a.confirm_expression:
                out.append(S(f"{label} waits until {_c(a.confirm_expression)}", a.provenance))
            if a.delay_expression:
                out.append(S(f"{label} waits before it starts: {_c(a.delay_expression)}", a.provenance))
    for t in transitions:
        out.append(S(f"Transition {t.name} ({t.description}) fires when {_c(t.expression)}", t.provenance))
    return out


def _cmd_sentences(c: Command, idx: int) -> list[Sentence]:
    S = lambda text, prov: Sentence(text=_end(text), provenance=[prov], paragraph=idx)
    out = [S(f"{c.name} is selected with command value {c.enum_value}", c.provenance),
           S(f"{c.name} is {'enabled' if c.enabled_default else 'disabled'} by default", c.provenance)]
    return out + _sfc_sentences(S, c.steps, c.transitions)


def _fail_sentences(m: EquipmentModule) -> list[Sentence]:
    return _fail_branch_sentences(m.fail_logic, "FAIL is set to", clear_text=True)


def _fail_branch_sentences(branches, setter: str, *, clear_text: bool) -> list[Sentence]:
    """The failure checks in evaluation order. ``setter`` is how the class kind words 'sets the failure to'."""
    n = len(branches)
    allp = [b.provenance for b in branches]
    out = [Sentence(text=f"The {n} failure checks run in order from 1 to {n}. The first condition that is true sets the failure, and a later "
                         "check is only reached when every earlier condition is false.", provenance=allp, paragraph=0)]
    for b in branches:
        text = f"Check {b.order}: if {_c(b.condition)}, {setter} {b.fail_value}"
        if b.failure_text in ('""', ""):
            text += " and the failure text is cleared" if clear_text else ""
        else:
            text += f" and the failure text is {_c(b.failure_text)}"
        out.append(Sentence(text=_end(text), provenance=[b.provenance], paragraph=0))
        if b.reached_via:
            parts = [f"{_c(v[3:] if v.startswith('IF ') else v[5:])} is {'true' if v.startswith('IF ') else 'false'}" for v in b.reached_via]
            out.append(Sentence(text=_end(f"Check {b.order} is only reached when " + "; ".join(parts)), provenance=[b.provenance], paragraph=0))
    return out


def _alarm_sentences(m: EquipmentModule) -> list[Sentence]:
    out = []
    for a in m.alarms:
        tied = ", ".join(x for x in (a.alm_attr, a.param1, a.param2) if x)
        out.append(Sentence(text=_end(f"Alarm {a.parameter}: priority {a.priority}, type {a.alarm_type}, {'enabled' if a.enabled else 'disabled'}, "
                                      f"{'exposed' if a.exposed else 'not exposed'}; tied to {tied}"), provenance=[a.provenance], paragraph=1))
    return out


def _monitor_sentences(m: EquipmentModule) -> list[Sentence]:
    conf = [x for x in m.monitors if x.configured]
    hold = sum(x.kind == "hold" for x in m.monitors)
    mp = Provenance(block_path="MONITOR")
    out = [Sentence(text=f"The class provides {hold} hold and {len(m.monitors) - hold} sentinel monitor slots, {len(m.monitors)} in total.", provenance=[mp], paragraph=2),
           Sentence(text=f"{len(conf)} slots are configured: {', '.join(x.slot for x in conf)}.", provenance=[x.provenance for x in conf] or [mp], paragraph=2)]
    for x in conf:
        d = f" ({x.description})" if x.description else ""
        out.append(Sentence(text=_end(f"Slot {x.slot}{d} is enabled by {', '.join(x.enabled_by)}"), provenance=[x.provenance], paragraph=2))
    out.append(Sentence(text="The remaining slots are unused template slots.", provenance=[mp], paragraph=2))
    return out


def _overview_sentences(m: EquipmentModule) -> list[Sentence]:
    h = Provenance(block_path="HEADER")
    md = m.metadata
    out = [Sentence(text=_end(f"{md.name} is described as {md.description}; its type is {md.type}"), provenance=[md.provenance], paragraph=0)]
    for e in m.embedded_modules:
        out.append(Sentence(text=_end(f"It drives the embedded module {e.name} ({e.description}), class {e.module_class}"), provenance=[e.provenance], paragraph=0))
    out.append(Sentence(text=_end("The operator commands are " + ", ".join(f"{c.name} ({c.enum_value})" for c in m.commands)),
                        provenance=[c.provenance for c in m.commands] or [h], paragraph=0))
    return out


def template_draft(module) -> SpecDraft:
    """Sections 6.1.5 to 6.1.7 (a phase class: 6.1.1 to 6.1.8) written by code. Identical input gives identical output."""
    if module.kind == "phase":
        return template_phase_draft(module)
    sec5 = [s for i, c in enumerate(module.commands) for s in _cmd_sentences(c, i)]
    sec6 = _fail_sentences(module) + _alarm_sentences(module) + _monitor_sentences(module)
    stamp = os.environ.get("DDS_FIXED_DATE") or datetime.now(UTC).isoformat(timespec="seconds")
    return SpecDraft(
        module_name=module.metadata.name, generated_at=stamp, model_versions={"explanation": "code templates (no model)"},
        sections=[Section(heading="Command Descriptions", number="6.1.5", sentences=sec5),
                  Section(heading="Failure and Alarm Behavior", number="6.1.6", sentences=sec6),
                  Section(heading="Operation Overview", number="6.1.7", sentences=_overview_sentences(module))],
        flags=[])


__all__ = ["action_bullets", "is_message_only", "iter_provenance", "template_draft"]


# ---- phase classes ------------------------------------------------------------------------------------------------

PHASE_SECTIONS = [("6.1.1", "Overview", None), ("6.1.2", "Synchronization", None), ("6.1.3", "Run Logic", "RUN_LOGIC"),
                  ("6.1.4", "Hold Logic", "HOLD_LOGIC"), ("6.1.5", "Stop Logic", "STOP_LOGIC"), ("6.1.6", "Abort Logic", "ABORT_LOGIC"),
                  ("6.1.7", "Restart Logic", "RESTART_LOGIC"), ("6.1.8", "Failure Conditions", None)]


def _n(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _phase_overview(p) -> list[Sentence]:
    md = p.metadata
    by_dir: dict[str, int] = {}
    for x in p.parameters:
        by_dir[x.direction] = by_dir.get(x.direction, 0) + 1
    S = lambda text, prov: Sentence(text=_end(text), provenance=[prov], paragraph=0)
    out = [S(f"{md.name} is described as {md.description}; it is a phase class in {md.category}", md.provenance),
           S(f"Its signature policy is {md.electronic_signature_policy}, and the export gives {md.partners} phase partners", md.provenance)]
    if p.logics:
        out.append(Sentence(text=_end("It runs " + str(len(p.logics)) + " state logics: " + ", ".join(
            f"{lg.name} ({_n(len(lg.steps), 'step')}, {_n(sum(len(s.actions) for s in lg.steps), 'action')})" for lg in p.logics)),
            provenance=[lg.provenance for lg in p.logics], paragraph=0))
    if p.parameters:
        out.append(Sentence(text=_end(f"It declares {len(p.parameters)} phase parameters (" + ", ".join(f"{d} {n}" for d, n in sorted(by_dir.items())) + ")"),
                            provenance=[x.provenance for x in p.parameters], paragraph=0))
    return out


def _phase_sync(p) -> list[Sentence]:
    if not p.phase_references:
        return [Sentence(text="The logic names no other phase classes.", provenance=[p.metadata.provenance], paragraph=0)]
    out = [Sentence(text=_end(f"The logic tests the running phase class against {len(p.phase_references)} named phases; the export holds no "
                              f"list of phase partners, so these names are the only phase-to-phase information in it"),
                    provenance=[r.provenance for r in p.phase_references], paragraph=0)]
    for r in p.phase_references:
        out.append(Sentence(text=_end(f"{r.name} is named in {', '.join(r.referenced_in)}"), provenance=[r.provenance], paragraph=0))
    return out


def _phase_logic(lg) -> list[Sentence]:
    S = lambda text, prov: Sentence(text=_end(text), provenance=[prov], paragraph=0)
    out = [S(f"{lg.name} ({lg.description}) is an instance of the composite {lg.definition}", lg.provenance)]
    return out + _sfc_sentences(S, lg.steps, lg.transitions)


def _phase_failure(p) -> list[Sentence]:
    out = _fail_branch_sentences(p.fail_logic, "the failure is set to", clear_text=False) if p.fail_logic else []
    used = [h for h in p.hold_conditions if h.configured]
    if p.hold_conditions:
        out.append(Sentence(text=_end(f"{len(used)} of {len(p.hold_conditions)} hold conditions are in use: " + ", ".join(h.slot for h in used)),
                            provenance=[h.provenance for h in used] or [p.hold_conditions[0].provenance], paragraph=1))
        out += [Sentence(text=_end(f"Hold condition {h.slot} ({h.description or 'no description'}) holds the phase when {_c(h.expression)}"),
                         provenance=[h.provenance], paragraph=1) for h in used]
    live = [x for x in p.sentinels if x.configured]
    if live:
        out.append(Sentence(text=_end(f"{len(live)} sentinel monitors are linked: " + ", ".join(x.slot for x in live)),
                            provenance=[x.provenance for x in live], paragraph=2))
        out += [Sentence(text=_end(f"Sentinel {x.slot} watches {x.monitored} through {x.condition_ref}"), provenance=[x.provenance], paragraph=2) for x in live]
    return out


def template_phase_draft(p) -> SpecDraft:
    """The explanation of a phase class, written by code from the verified data."""
    logics = {lg.name: lg for lg in p.logics}
    sections = []
    for number, heading, key in PHASE_SECTIONS:
        if key is not None:
            sentences = _phase_logic(logics[key]) if key in logics else []
        else:
            sentences = {"6.1.1": _phase_overview, "6.1.2": _phase_sync, "6.1.8": _phase_failure}[number](p)
        if sentences:
            sections.append(Section(heading=heading, number=number, sentences=sentences))
    stamp = os.environ.get("DDS_FIXED_DATE") or datetime.now(UTC).isoformat(timespec="seconds")
    return SpecDraft(module_name=p.metadata.name, generated_at=stamp, model_versions={"explanation": "code templates (no model)"},
                     sections=sections, flags=[])
