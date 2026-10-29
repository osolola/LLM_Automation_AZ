"""The class parameter table, built by code straight from the export (no model). One row per class ATTRIBUTE."""

from __future__ import annotations

from dataclasses import dataclass

from src.ingest.splitter import children, read_props, split_blocks
from src.ingest.store import ChunkStore

_TYPES = {
    "BOOLEAN": "Boolean", "FLOAT": "Floating point", "UNICODE_STRING": "String", "STRING": "String", "ENUMERATION_VALUE": "Named Set",
    "UINT8": "8 bit unsigned integer", "UINT16": "16 bit unsigned integer", "UINT32": "32 bit unsigned integer",
    "INT8": "8 bit signed integer", "INT16": "16 bit signed integer", "INT32": "32 bit signed integer", "EVENT": "Alarm",
    "ENUMERATION_SET": "Option bitstring",
}
_CONNECTION = {"INPUT": "Input", "OUTPUT": "Output", "INTERNAL_SOURCE": "Internal read only", "INTERNAL_SINK": "Internal write only"}


@dataclass(frozen=True)
class ParamRow:
    name: str
    type: str
    category: str
    connection: str
    value: str
    notes: str
    raw_type: str = ""


def _is_true(v: str | None) -> bool:
    return (v or "").strip().upper() in ("T", "TRUE")


def _alarm_text(v: dict[str, str]) -> str:
    lines = [f"Alarm type: {v.get('ATYP', '')}", f"Priority: {v.get('PRIORITY_NAME', '')}", f"Enabled: {'T' if _is_true(v.get('ENAB')) else 'F'}"]
    if v.get("ALMATTR"):
        lines.append(f"Alarm parameter: {v['ALMATTR']}")
    for k in ("PARAM1", "PARAM2"):
        if v.get(k):
            lines.append(f"{k}: {v[k]}")
    return "\n".join(lines)


def _value_text(raw_type: str, v: dict[str, str]) -> str:
    if raw_type == "EVENT":
        return _alarm_text(v)
    if "SET" in v and "STRING_VALUE" in v:
        return f"{v['STRING_VALUE']} ({v['SET']})"
    cv = v.get("CV")
    if cv is None:
        opts = sorted(k for k, val in v.items() if k.startswith("OPTION") and _is_true(val))
        return ", ".join(opts)
    return ("True" if _is_true(cv) else "False") if raw_type == "BOOLEAN" else cv


def class_parameter_rows(store: ChunkStore) -> list[ParamRow]:
    """Every class-level ATTRIBUTE, in source order, with type, category, connection, class value and notes."""
    entry = store.by_name("ATTRIBUTE_LIST")
    text = store.text(entry)
    blocks = split_blocks(text)
    instances = {b.name: b for b in blocks if b.keyword == "ATTRIBUTE_INSTANCE"}
    rows: list[ParamRow] = []
    for b in blocks:
        if b.keyword != "ATTRIBUTE":
            continue
        p = read_props(b, text)
        raw_type = b.attrs.get("TYPE", "")
        inst = instances.get(b.name)
        value_props: dict[str, str] = {}
        notes: list[str] = []
        if inst is not None:
            kids = children(inst, text)
            vb = next((k for k in kids if k.keyword == "VALUE"), None)
            value_props = read_props(vb, text) if vb is not None else {}
            hp = next((k for k in kids if k.keyword == "HISTORY_DATA_POINT"), None)
            if hp is not None:
                h = read_props(hp, text)
                notes.append(f"History {hp.attrs.get('FIELD', 'CV')}: {h.get('SAMPLE_PERIOD_SECONDS', '?')} s / {h.get('RECORD_AT_LEAST_EVERY_MINUTES', '?')} min")
            if _is_true(read_props(inst, text).get("EXPOSE")):
                notes.append("Exposed")
        flags = []
        if _is_true(p.get("READONLY")):
            flags.append("Read-only")
        if p.get("EDITABLE", "").upper() in ("F", "FALSE"):
            flags.append("Not editable")
        if p.get("CONFIGURABLE", "").upper() in ("F", "FALSE"):
            flags.append("Not configurable")
        notes = [n for n in notes if n.startswith("History")] + [", ".join(flags)] * bool(flags) + [n for n in notes if not n.startswith("History")]
        category = "Alarm" if raw_type == "EVENT" else p.get("GROUP", "")
        rows.append(ParamRow(b.name, _TYPES.get(raw_type, raw_type), category, _CONNECTION.get(p.get("CONNECTION", ""), "Internal"),
                             _value_text(raw_type, value_props), "\n".join(notes), raw_type))
    return rows


def embedded_parameter_instance_count(store: ChunkStore) -> int:
    """Parameter instances that are not class parameters: those of embedded blocks and modules, and built-in system parameters."""
    text = store.text(store.by_name("ATTRIBUTE_LIST"))
    blocks = split_blocks(text)
    declared = {b.name for b in blocks if b.keyword == "ATTRIBUTE"}
    return sum(1 for b in blocks if b.keyword == "ATTRIBUTE_INSTANCE" and b.name not in declared)
