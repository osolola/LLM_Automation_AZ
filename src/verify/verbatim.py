"""Every value the model claims to have copied must appear verbatim in the chunk it cites."""

from __future__ import annotations

import re

from src.ingest.store import ChunkEntry, ChunkStore
from src.schemas import EquipmentModule
from src.verify.report import VerifyReport

_JOIN = re.compile(r'"[ \t]*\n[ \t]*"')


def norm(s: str) -> str:
    """Normalize line endings and trailing whitespace only. Case, quotes and inner spacing are untouched."""
    return "\n".join(line.rstrip() for line in s.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def collapse(s: str) -> str:
    """Whitespace-collapsed form, used only for logic conditions that the source wraps across lines."""
    return re.sub(r"\s+", " ", s).strip()


def in_chunk(value: str, chunk_text: str, *, flat: bool = False) -> bool:
    """True if ``value`` occurs in ``chunk_text`` as written, or as FHX-escaped (``"`` written as ``""``)."""
    raw = norm(chunk_text)
    # FHX splits a long string into adjacent literals ("abc"\n  "def"); the value is their concatenation
    texts = [raw, _JOIN.sub("", raw)]
    cands = {norm(value), norm(value).replace('"', '""')}
    if flat:
        texts = [collapse(t) for t in texts]
        cands = {collapse(c) for c in cands}
    return any(c in t for t in texts for c in cands)


def _num_text(x: float) -> str:
    return f"{x:g}"


class Checker:
    """Checks values against the chunk their provenance points at. Shared by every kind of spec."""

    def __init__(self, store: ChunkStore) -> None:
        self.r = VerifyReport()
        self.store = store

    def _text(self, prov_path: str) -> tuple[ChunkEntry | None, str]:
        e = self.store.resolve(prov_path)
        return e, (self.store.text(e) if e else "")

    def s(self, path: str, value: str | None, prov: str, *, flat: bool = False, strip_prefix: bool = False) -> None:
        if value is None or value == "":
            return
        e, text = self._text(prov)
        needle = re.sub(r"^(IF|ELSE) ", "", value) if strip_prefix else value
        ok = e is not None and in_chunk(needle, text, flat=flat)
        self.r.check(ok, "verbatim", path, "value present verbatim in " + (e.file if e else f"<unresolved {prov}>"), value, e.file if e else "")

    def n(self, path: str, value: float, prov: str) -> None:
        e, text = self._text(prov)
        self.r.check(e is not None and _num_text(value) in text, "verbatim", path, "digits present in chunk", str(value), e.file if e else "")

    def sfc(self, base: str, steps, transitions) -> None:
        """Steps, actions and transitions: the part an equipment module command and a phase logic have in common."""
        for si, st in enumerate(steps):
            sp = f"{base}.steps[{si}]"
            self.s(f"{sp}.name", st.name, st.provenance.block_path)
            self.s(f"{sp}.description", st.description, st.provenance.block_path)
            for ai, a in enumerate(st.actions):
                ap = f"{sp}.actions[{ai}]"
                for f in ("id", "description", "qualifier", "expression", "confirm_expression", "delay_expression"):
                    self.s(f"{ap}.{f}", getattr(a, f), a.provenance.block_path)
        for ti, t in enumerate(transitions):
            for f in ("name", "description", "expression"):
                self.s(f"{base}.transitions[{ti}].{f}", getattr(t, f), t.provenance.block_path)

    def fail_logic(self, branches) -> None:
        for i, b in enumerate(branches):
            p = b.provenance.block_path
            self.s(f"fail_logic[{i}].condition", b.condition, p, flat=True)
            self.s(f"fail_logic[{i}].fail_value", b.fail_value, p, flat=True)
            self.s(f"fail_logic[{i}].failure_text", b.failure_text, p, flat=True)
            for j, v in enumerate(b.reached_via):
                self.s(f"fail_logic[{i}].reached_via[{j}]", v, p, flat=True, strip_prefix=True)

    def alarms_and_history(self, alarms, history) -> None:
        for i, a in enumerate(alarms):
            for f in ("parameter", "priority", "alarm_type", "alm_attr", "param1", "param2"):
                self.s(f"alarms[{i}].{f}", getattr(a, f), a.provenance.block_path)
        for i, h in enumerate(history):
            name, _, fld = h.parameter.partition(".")
            p = h.provenance.block_path
            self.s(f"history[{i}].parameter", name, p)
            self.s(f"history[{i}].parameter.field", fld, p)
            self.s(f"history[{i}].data_characteristic", h.data_characteristic, p)
            self.s(f"history[{i}].data_representation", h.data_representation, p)
            self.n(f"history[{i}].sample_period_seconds", h.sample_period_seconds, p)
            self.n(f"history[{i}].record_at_least_every_minutes", h.record_at_least_every_minutes, p)
            self.n(f"history[{i}].deviation_limit", h.deviation_limit, p)


def verify_extraction(module: EquipmentModule, store: ChunkStore) -> VerifyReport:
    """Check every string and number the model transcribed against the chunk named by its provenance."""
    c = Checker(store)
    s, n = c.s, c.n
    enum_chunk = next(e for e in store.entries if e.keyword == "ENUMERATION_SET")

    m = module.metadata
    mp = m.provenance.block_path
    for f in ("name", "category", "description", "type", "sub_type", "instrument_area_display", "detail_display",
              "primary_control_display", "electronic_signature_policy", "last_modified_by", "last_modified_at"):
        s(f"metadata.{f}", getattr(m, f), mp)
    n("metadata.period", m.period, mp)

    for v, name in module.enumeration.items():
        c.r.check(in_chunk(name, store.text(enum_chunk)), "verbatim", f"enumeration[{v}]", f"name in {enum_chunk.file}", name, enum_chunk.file)
        c.r.check(f"VALUE={v}" in store.text(enum_chunk), "verbatim", f"enumeration[{v}] value", "VALUE= in chunk", str(v), enum_chunk.file)

    for ci, cmd in enumerate(module.commands):
        s(f"commands[{ci}].block", cmd.block, cmd.provenance.block_path)
        c.sfc(f"commands[{ci}]", cmd.steps, cmd.transitions)

    c.alarms_and_history(module.alarms, module.history)

    for i, x in enumerate(module.monitors):
        s(f"monitors[{i}].slot", x.slot, x.provenance.block_path)
        s(f"monitors[{i}].description", x.description, x.provenance.block_path)

    for i, e in enumerate(module.embedded_modules):
        for f in ("name", "module_class", "description", "ownership"):
            s(f"embedded_modules[{i}].{f}", getattr(e, f), e.provenance.block_path)

    c.fail_logic(module.fail_logic)
    return c.r


def verify_phase(phase, store: ChunkStore) -> VerifyReport:
    """The same check for a phase class: every transcribed string must appear in the chunk it cites."""
    c = Checker(store)
    m = phase.metadata
    for f in ("name", "category", "description", "electronic_signature_policy", "last_modified_by", "last_modified_at"):
        c.s(f"metadata.{f}", getattr(m, f), m.provenance.block_path)
    for i, p in enumerate(phase.parameters):
        for f in ("name", "type", "direction", "group", "description"):
            c.s(f"parameters[{i}].{f}", getattr(p, f), p.provenance.block_path)
    for i, lg in enumerate(phase.logics):
        c.s(f"logics[{i}].name", lg.name, lg.provenance.block_path)
        c.s(f"logics[{i}].definition", lg.definition, lg.provenance.block_path)
        c.sfc(f"logics[{i}]", lg.steps, lg.transitions)
    c.fail_logic(phase.fail_logic)
    for i, h in enumerate(phase.hold_conditions):
        c.s(f"hold_conditions[{i}].description", h.description, h.provenance.block_path)
        c.s(f"hold_conditions[{i}].expression", h.expression, h.provenance.block_path)
    for i, x in enumerate(phase.sentinels):
        for f in ("monitored", "condition_ref", "failed_ref"):
            c.s(f"sentinels[{i}].{f}", getattr(x, f), x.provenance.block_path)
    for i, r in enumerate(phase.phase_references):
        c.s(f"phase_references[{i}].name", r.name, r.provenance.block_path)
    c.alarms_and_history(phase.alarms, phase.history)
    return c.r
