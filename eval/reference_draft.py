"""A template-written, fully grounded draft. Used ONLY as a baseline input for evaluation (never as pipeline output)."""

from __future__ import annotations

from datetime import UTC, datetime

from src.schemas import EquipmentModule, Section, Sentence, SpecDraft


def _s(text: str, para: int, *paths: str) -> Sentence:
    return Sentence(text=text, provenance=[{"block_path": p} for p in paths], paragraph=para)


def reference_draft(m: EquipmentModule) -> SpecDraft:
    s5: list[Sentence] = []
    for pi, c in enumerate(m.commands):
        s5.append(_s(f"The {c.name} command has enumeration value {c.enum_value}.", pi, c.provenance.block_path))
        for st in c.steps:
            for a in st.actions:
                s5.append(_s(f"In step {st.name}, action {a.id} is described as {a.description}.", pi, a.provenance.block_path))
        for t in c.transitions:
            s5.append(_s(f"Transition {t.name} is described as {t.description}.", pi, t.provenance.block_path))
    s6 = [_s("The checks are made in evaluation order, evaluation stops at the first matching condition, and a later check is only "
             "reached when every earlier condition is false.", 0, "MODULE_CLASS/FAIL_EXPRESSION")]
    s6 += [_s(f"Check {b.order} tests {b.condition} and sets FAIL to {b.fail_value}.", 0, b.provenance.block_path) for b in m.fail_logic]
    s6 += [_s(f"Alarm {a.parameter} has priority {a.priority} and type {a.alarm_type}.", 1 + i, a.provenance.block_path)
           for i, a in enumerate(m.alarms)]
    conf = [x for x in m.monitors if x.configured]
    s6 += [_s("The class provides 16 hold monitor slots and 16 sentinel monitor slots.", 10, "MONITOR"),
           _s(f"Exactly {len(conf)} of the {len(m.monitors)} slots are configured: " + " and ".join(x.slot for x in conf) + ".", 10,
              conf[0].provenance.block_path),
           _s("The remaining slots are unused template slots.", 10, "MONITOR")]
    e = m.embedded_modules[0]
    s7 = [_s(f"This class is described as {m.metadata.description}.", 0, "HEADER"),
          _s(f"It drives the embedded module {e.name} of class {e.module_class}.", 0, e.provenance.block_path),
          _s("The selectable commands are " + ", ".join(c.name for c in m.commands) + ".", 0, "HEADER")]
    return SpecDraft(module_name=m.metadata.name, generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
                     model_versions={"reference": "template"},
                     sections=[Section(heading="Command Descriptions", number="6.1.5", sentences=s5),
                               Section(heading="Failure and Alarm Behavior", number="6.1.6", sentences=s6),
                               Section(heading="Operation Overview", number="6.1.7", sentences=s7)], flags=[])
