"""Every value the model claims to have copied must appear verbatim in the chunk it cites."""

from __future__ import annotations

import re

from src.ingest.store import ChunkEntry, ChunkStore
from src.schemas import EquipmentModule
from src.verify.report import VerifyReport


def norm(s: str) -> str:
    """Normalize line endings and trailing whitespace only. Case, quotes and inner spacing are untouched."""
    return "\n".join(line.rstrip() for line in s.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def collapse(s: str) -> str:
    """Whitespace-collapsed form, used only for logic conditions that the source wraps across lines."""
    return re.sub(r"\s+", " ", s).strip()


def in_chunk(value: str, chunk_text: str, *, flat: bool = False) -> bool:
    """True if ``value`` occurs in ``chunk_text`` as written, or as FHX-escaped (``"`` written as ``""``)."""
    text = norm(chunk_text)
    cands = {norm(value), norm(value).replace('"', '""')}
    if flat:
        text = collapse(text)
        cands = {collapse(c) for c in cands}
    return any(c in text for c in cands)


def _num_text(x: float) -> str:
    return f"{x:g}"


def verify_extraction(module: EquipmentModule, store: ChunkStore) -> VerifyReport:
    """Check every string and number the model transcribed against the chunk named by its provenance."""
    r = VerifyReport()
    enum_chunk = next(e for e in store.entries if e.keyword == "ENUMERATION_SET")

    def text_for(prov_path: str) -> tuple[ChunkEntry | None, str]:
        e = store.resolve(prov_path)
        return e, (store.text(e) if e else "")

    def s(path: str, value: str | None, prov: str, *, flat: bool = False, strip_prefix: bool = False) -> None:
        if value is None or value == "":
            return
        e, text = text_for(prov)
        needle = re.sub(r"^(IF|ELSE) ", "", value) if strip_prefix else value
        ok = e is not None and in_chunk(needle, text, flat=flat)
        r.check(ok, "verbatim", path, "value present verbatim in " + (e.file if e else f"<unresolved {prov}>"), value, e.file if e else "")

    def n(path: str, value: float, prov: str) -> None:
        e, text = text_for(prov)
        r.check(e is not None and _num_text(value) in text, "verbatim", path, "digits present in chunk", str(value), e.file if e else "")

    m = module.metadata
    mp = m.provenance.block_path
    for f in ("name", "category", "description", "type", "sub_type", "instrument_area_display", "detail_display",
              "primary_control_display", "electronic_signature_policy", "last_modified_by", "last_modified_at"):
        s(f"metadata.{f}", getattr(m, f), mp)
    n("metadata.period", m.period, mp)

    for v, name in module.enumeration.items():
        r.check(in_chunk(name, store.text(enum_chunk)), "verbatim", f"enumeration[{v}]", f"name in {enum_chunk.file}", name, enum_chunk.file)
        r.check(f"VALUE={v}" in store.text(enum_chunk), "verbatim", f"enumeration[{v}] value", "VALUE= in chunk", str(v), enum_chunk.file)

    for ci, c in enumerate(module.commands):
        cp = f"commands[{ci}]"
        s(f"{cp}.block", c.block, c.provenance.block_path)
        for si, st in enumerate(c.steps):
            sp = f"{cp}.steps[{si}]"
            s(f"{sp}.name", st.name, st.provenance.block_path)
            s(f"{sp}.description", st.description, st.provenance.block_path)
            for ai, a in enumerate(st.actions):
                ap = f"{sp}.actions[{ai}]"
                for f in ("id", "description", "qualifier", "expression", "confirm_expression", "delay_expression"):
                    s(f"{ap}.{f}", getattr(a, f), a.provenance.block_path)
        for ti, t in enumerate(c.transitions):
            for f in ("name", "description", "expression"):
                s(f"{cp}.transitions[{ti}].{f}", getattr(t, f), t.provenance.block_path)

    for i, a in enumerate(module.alarms):
        for f in ("parameter", "priority", "alarm_type", "alm_attr", "param1", "param2"):
            s(f"alarms[{i}].{f}", getattr(a, f), a.provenance.block_path)

    for i, x in enumerate(module.monitors):
        s(f"monitors[{i}].slot", x.slot, x.provenance.block_path)
        s(f"monitors[{i}].description", x.description, x.provenance.block_path)

    for i, h in enumerate(module.history):
        name, _, fld = h.parameter.partition(".")
        s(f"history[{i}].parameter", name, h.provenance.block_path)
        s(f"history[{i}].parameter.field", fld, h.provenance.block_path)
        s(f"history[{i}].data_characteristic", h.data_characteristic, h.provenance.block_path)
        s(f"history[{i}].data_representation", h.data_representation, h.provenance.block_path)
        n(f"history[{i}].sample_period_seconds", h.sample_period_seconds, h.provenance.block_path)
        n(f"history[{i}].record_at_least_every_minutes", h.record_at_least_every_minutes, h.provenance.block_path)
        n(f"history[{i}].deviation_limit", h.deviation_limit, h.provenance.block_path)

    for i, e in enumerate(module.embedded_modules):
        for f in ("name", "module_class", "description", "ownership"):
            s(f"embedded_modules[{i}].{f}", getattr(e, f), e.provenance.block_path)

    for i, b in enumerate(module.fail_logic):
        p = b.provenance.block_path
        s(f"fail_logic[{i}].condition", b.condition, p, flat=True)
        s(f"fail_logic[{i}].fail_value", b.fail_value, p, flat=True)
        s(f"fail_logic[{i}].failure_text", b.failure_text, p, flat=True)
        for j, v in enumerate(b.reached_via):
            s(f"fail_logic[{i}].reached_via[{j}]", v, p, flat=True, strip_prefix=True)
    return r
