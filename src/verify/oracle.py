"""Deterministic ground truth built straight from the chunks, with no model involved.

The oracle is used (a) by verification, to cross-check what the LLM extracted, and (b) by tests and the API
mock mode as a fixture. It never writes the document.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.ingest.sfc import build_steps_and_transitions, read_sfc
from src.ingest.splitter import RawBlock, children, decode_string, read_props, split_blocks
from src.ingest.store import ChunkStore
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
from src.verify.stparse import fail_branches

_MONITOR_REF = re.compile(r"'\^/MONITOR/((?:HM|SM)_\d\d)\.CV'\s*:=\s*(TRUE|FALSE)\s*;")


def _bool(v: str | None) -> bool:
    return (v or "").strip().upper() in ("T", "TRUE")


def _prov(store: ChunkStore, path: str, needle: str | None = None, after: str | None = None) -> Provenance:
    entry = store.resolve(path)
    assert entry is not None, f"path {path} resolves to no chunk"
    lines = store.locate(entry, needle, after) if needle else None
    return Provenance(block_path=path, chunk_file=entry.file,
                      start_line=lines[0] if lines else None, end_line=lines[1] if lines else None)


def _blocks(store: ChunkStore, chunk: str) -> tuple[str, list[RawBlock]]:
    text = store.text(store.by_name(chunk))
    return text, split_blocks(text)


def _value_props(inst: RawBlock, text: str) -> dict[str, str]:
    v = next((c for c in children(inst, text) if c.keyword == "VALUE"), None)
    return read_props(v, text) if v else {}


def build_metadata(store: ChunkStore) -> ClassMetadata:
    text, (cls,) = _blocks(store, "HEADER")
    p = read_props(cls, text)
    head = text[cls.start : cls.body_start]
    when = re.search(r'time=\d+\s*/\*\s*"([^"]+)"', head)
    return ClassMetadata(
        name=cls.name, category=cls.attrs["CATEGORY"], description=p["DESCRIPTION"], period=int(p["PERIOD"]),
        type=p["TYPE"], sub_type=p["SUB_TYPE"], primary_control_display=p.get("PRIMARY_CONTROL_DISPLAY", ""),
        instrument_area_display=p["INSTRUMENT_AREA_DISPLAY"], detail_display=p["DETAIL_DISPLAY"], nvm=_bool(p["NVM"]),
        electronic_signature_policy=p["ELECTRONIC_SIGNATURE_POLICY"], last_modified_by=cls.attrs["user"],
        last_modified_at=when.group(1) if when else "", provenance=_prov(store, "HEADER"),
    )


def build_enumeration(store: ChunkStore) -> tuple[dict[int, str], str]:
    entry = next(e for e in store.entries if e.keyword == "ENUMERATION_SET")
    text, (es,) = _blocks(store, entry.name)
    return {int(e.attrs["VALUE"]): e.attrs["NAME"] for e in children(es, text) if e.keyword == "ENTRY"}, entry.name


def build_commands(store: ChunkStore, enumeration: dict[int, str]) -> list[Command]:
    out: list[Command] = []
    for e in sorted((e for e in store.entries if re.fullmatch(r"COMMAND_\d+", e.name)), key=lambda e: e.name):
        src = read_sfc(store, e)
        assert src is not None, f"{e.name} has no SFC"
        steps, transitions = build_steps_and_transitions(store, src, e.name)
        n = int(e.name.split("_")[1])
        out.append(Command(name=enumeration[n], block=e.name, enum_value=n, enabled_default=_bool(src.enabled_cv or "T"),
                           steps=steps, transitions=transitions, provenance=_prov(store, e.name)))
    return out


def build_alarms(store: ChunkStore) -> list[Alarm]:
    text, blocks = _blocks(store, "ALARMS")
    out = []
    for b in blocks:
        v, ip = _value_props(b, text), read_props(b, text)
        out.append(Alarm(
            parameter=b.name, priority=v["PRIORITY_NAME"], alarm_type=v["ATYP"], enabled=_bool(v["ENAB"]),
            alm_attr=v["ALMATTR"], param1=v.get("PARAM1") or None, param2=v.get("PARAM2") or None,
            exposed=_bool(ip.get("EXPOSE")), provenance=_prov(store, f"ALARMS/{b.name}", f'ATTRIBUTE_INSTANCE NAME="{b.name}"')))
    return out


def build_history(store: ChunkStore) -> list[HistorySetting]:
    text, blocks = _blocks(store, "HISTORY")
    out = []
    for b in blocks:
        h = next(c for c in children(b, text) if c.keyword == "HISTORY_DATA_POINT")
        p = read_props(h, text)
        out.append(HistorySetting(
            parameter=f"{b.name}.{h.attrs['FIELD']}", enabled=_bool(p["ENABLED"]),
            sample_period_seconds=int(p["SAMPLE_PERIOD_SECONDS"]),
            record_at_least_every_minutes=int(p["RECORD_AT_LEAST_EVERY_MINUTES"]),
            compression_enabled=_bool(p["COMPRESSION_ENABLED"]), data_characteristic=p["DATA_CHARACTERISTIC"],
            data_representation=p["DATA_REPRESENTATION"], deviation_limit=float(p["DEVIATION_LIMIT_FOR_COMPRESSION"]),
            provenance=_prov(store, f"HISTORY/{b.name}", f'ATTRIBUTE_INSTANCE NAME="{b.name}"')))
    return out


def build_embedded(store: ChunkStore) -> list[EmbeddedModule]:
    out = []
    for e in store.entries:
        if e.role == "sub" and e.keyword == "MODULE_BLOCK":
            text, (b,) = _blocks(store, e.name)
            p = read_props(b, text)
            out.append(EmbeddedModule(name=b.name, module_class=b.attrs["MODULE"], description=p.get("DESCRIPTION", ""),
                                      ownership=p.get("OWNERSHIP", ""), provenance=_prov(store, e.name)))
    return out


def monitor_enablers(commands: list[Command]) -> dict[str, list[str]]:
    """slot -> commands whose action logic assigns it TRUE (the definition of 'configured')."""
    en: dict[str, list[str]] = {}
    for c in commands:
        for s in c.steps:
            for a in s.actions:
                for slot, val in _MONITOR_REF.findall(a.expression):
                    if val == "TRUE" and c.name not in en.setdefault(slot, []):
                        en[slot].append(c.name)
    return {k: v for k, v in en.items() if v}


def build_monitors(store: ChunkStore, commands: list[Command]) -> list[Monitor]:
    text = store.text(store.by_name("MONITOR"))
    en = monitor_enablers(commands)
    descs = {m.group(1): m.group(2) for m in re.finditer(
        r'ATTRIBUTE_INSTANCE NAME="HM(\d\d)/DESC"\s*\{\s*VALUE \{ CV=("(?:[^"]|"")*") \}', text)}
    out = []
    for kind, prefix in (("hold", "HM"), ("sentinel", "SM")):
        for i in range(1, 17):
            slot = f"{prefix}_{i:02d}"
            d = decode_string(descs[f"{i:02d}"]) if kind == "hold" and f"{i:02d}" in descs else None
            out.append(Monitor(slot=slot, kind=kind, configured=slot in en, description=d, enabled_by=en.get(slot, []),
                               provenance=_prov(store, f"MONITOR/{slot}", f'NAME="{slot}"')))
    return out


def fail_expression(store: ChunkStore) -> str:
    """The full FAIL_EXPRESSION text. FHX splits long strings into adjacent literals; read_props joins them."""
    text = store.text(store.by_name("FAIL_EXPRESSION"))
    (inst,) = split_blocks(text)
    return _value_props(inst, text)["EXPRESSION"]


def build_fail_logic(store: ChunkStore) -> list[FailLogicBranch]:
    expr = fail_expression(store)
    out = []
    for i, b in enumerate(fail_branches(expr), 1):
        out.append(FailLogicBranch(order=i, condition=b["condition"], fail_value=b["fail_value"],
                                   failure_text=b["failure_text"], reached_via=b["reached_via"],
                                   provenance=_prov(store, f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    return out


def build_oracle(chunk_dir: Path):
    """Build the full spec from ``chunk_dir`` using code only: an :class:`EquipmentModule`, or a :class:`PhaseClass` for a phase."""
    store = ChunkStore(chunk_dir)
    if store.kind == "phase":
        from src.verify.oracle_phase import build_phase
        return build_phase(store)
    enumeration, _ = build_enumeration(store)
    commands = build_commands(store, enumeration)
    return EquipmentModule(
        metadata=build_metadata(store), enumeration=enumeration, commands=commands, alarms=build_alarms(store),
        monitors=build_monitors(store, commands), history=build_history(store), embedded_modules=build_embedded(store),
        fail_logic=build_fail_logic(store))
