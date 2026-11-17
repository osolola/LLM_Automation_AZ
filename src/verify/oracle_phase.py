"""The code reader for a batch phase class: builds a PhaseClass straight from the chunks, with no model involved."""

from __future__ import annotations

import re

from src.ingest.sfc import build_steps_and_transitions, prov, read_sfc, value_props
from src.ingest.splitter import read_props, split_blocks
from src.ingest.store import ChunkStore
from src.schemas import FailLogicBranch, PhaseClass, Provenance
from src.schemas.phase import (
    HoldCondition,
    PhaseMetadata,
    PhaseParameter,
    PhaseReference,
    SentinelLink,
    SfcLogic,
)
from src.verify.oracle import build_alarms, build_history, fail_expression
from src.verify.stparse import PHASE_DIALECT, fail_branches

LOGIC_ORDER = ("RUN_LOGIC", "HOLD_LOGIC", "STOP_LOGIC", "ABORT_LOGIC", "RESTART_LOGIC")
_PHASE_REF = re.compile(r"""'\^/CLASS\.CV'\s*=\s*"([^"]+)\"""")
_HOLD_DESC = re.compile(r"""'\^/HM(\d\d)/DESC\.CV'\s*:=\s*"((?:[^"]|"")*)"\s*;""")


def _bool(v: str | None) -> bool:
    return (v or "").strip().upper() in ("T", "TRUE")


def _chunk(store: ChunkStore, name: str):
    text = store.text(store.by_name(name))
    return text, split_blocks(text)


def build_metadata(store: ChunkStore) -> PhaseMetadata:
    text, (cls,) = _chunk(store, "HEADER")
    p = read_props(cls, text)
    when = re.search(r'time=\d+\s*/\*\s*"([^"]+)"', text[cls.start : cls.body_start])
    return PhaseMetadata(
        name=cls.name, category=cls.attrs["CATEGORY"], description=p.get("DESCRIPTION", ""), partners=int(p.get("PARTNERS", "0")),
        electronic_signature_policy=p.get("ELECTRONIC_SIGNATURE_POLICY", ""), last_modified_by=cls.attrs.get("user", ""),
        last_modified_at=when.group(1) if when else "", provenance=prov(store, "HEADER"))


def build_parameters(store: ChunkStore) -> list[PhaseParameter]:
    text, blocks = _chunk(store, "PHASE_PARAMETERS")
    out = []
    for b in blocks:
        if b.keyword != "BATCH_PHASE_PARAMETER":
            continue
        p = read_props(b, text)
        out.append(PhaseParameter(
            name=b.name, type=b.attrs.get("TYPE", ""), direction=b.attrs.get("DIRECTION", ""),
            group=p.get("GROUP", ""), description=p.get("DESCRIPTION") or None,
            provenance=prov(store, f"PHASE_PARAMETERS/{b.name}", f'BATCH_PHASE_PARAMETER NAME="{b.name}"')))
    return out


def build_logics(store: ChunkStore) -> list[SfcLogic]:
    out = []
    for name in LOGIC_ORDER:
        try:
            entry = store.by_name(name)
        except KeyError:
            continue
        src = read_sfc(store, entry)
        if src is None:
            continue
        fb = split_blocks(src.text)[0]
        steps, transitions = build_steps_and_transitions(store, src, name)
        out.append(SfcLogic(name=name, description=read_props(fb, src.text).get("DESCRIPTION", ""), definition=fb.attrs.get("DEFINITION", ""),
                            steps=steps, transitions=transitions, provenance=prov(store, name)))
    return out


def build_hold_conditions(store: ChunkStore) -> list[HoldCondition]:
    try:
        text, blocks = _chunk(store, "HOLD_CONDITIONS")
    except KeyError:
        return []
    descs: dict[str, str] = {}
    for b in blocks:
        if b.name == "CND_DESC/T_EXPRESSION":
            descs = {m.group(1): m.group(2).replace('""', '"') for m in _HOLD_DESC.finditer(value_props(b, text).get("EXPRESSION", ""))}
    out = []
    for b in blocks:
        m = re.fullmatch(r"HM(\d\d)/T_EXPRESSION", b.name)
        if not m:
            continue
        expr = value_props(b, text).get("EXPRESSION", "")
        out.append(HoldCondition(slot=f"HM_{m.group(1)}", description=descs.get(m.group(1)), expression=expr,
                                 configured=expr.strip().upper() != "FALSE",
                                 provenance=prov(store, f"HOLD_CONDITIONS/HM{m.group(1)}", f'NAME="HM{m.group(1)}/T_EXPRESSION"')))
    return out


def build_sentinels(store: ChunkStore) -> list[SentinelLink]:
    try:
        text, blocks = _chunk(store, "SENTINELS")
    except KeyError:
        return []
    refs: dict[str, dict[str, str]] = {}
    for b in blocks:
        m = re.fullmatch(r"FAIL_MONITOR/SENTINEL_ENG/(SM_DESC|SM_CND|SM_FAIL)_(\d\d)", b.name)
        if m:
            refs.setdefault(m.group(2), {})[m.group(1)] = value_props(b, text).get("REF", "")
    out = []
    for nn in sorted(refs):
        r = refs[nn]
        out.append(SentinelLink(slot=f"SM_{nn}", monitored=r.get("SM_DESC", ""), condition_ref=r.get("SM_CND", ""),
                                failed_ref=r.get("SM_FAIL") or None, configured="#DUMMY#" not in r.get("SM_CND", "#DUMMY#"),
                                provenance=prov(store, f"SENTINELS/SM_{nn}", f'NAME="FAIL_MONITOR/SENTINEL_ENG/SM_DESC_{nn}"')))
    return out


def build_phase_references(logics: list[SfcLogic]) -> list[PhaseReference]:
    """Phase classes the logic tests ``CLASS`` against with ``=``, in first-seen order, with where each is named."""
    seen: dict[str, tuple[list[str], Provenance]] = {}
    for lg in logics:
        for t in lg.transitions:
            for name in _PHASE_REF.findall(t.expression.replace('""', '"')):
                where, p = seen.setdefault(name, ([], t.provenance))
                if f"{lg.name}/{t.name}" not in where:
                    where.append(f"{lg.name}/{t.name}")
    return [PhaseReference(name=n, referenced_in=w, provenance=p) for n, (w, p) in seen.items()]


def _has(store: ChunkStore, name: str) -> bool:
    try:
        store.by_name(name)
        return True
    except KeyError:
        return False


def build_fail_logic(store: ChunkStore) -> list[FailLogicBranch]:
    out = []
    for i, b in enumerate(fail_branches(fail_expression(store), PHASE_DIALECT), 1):
        out.append(FailLogicBranch(order=i, condition=b["condition"], fail_value=b["fail_value"], failure_text=b["failure_text"],
                                   reached_via=b["reached_via"], provenance=prov(store, f"BATCH_EQUIPMENT_PHASE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    return out


def build_phase(store: ChunkStore) -> PhaseClass:
    logics = build_logics(store)
    return PhaseClass(metadata=build_metadata(store), parameters=build_parameters(store), logics=logics, fail_logic=build_fail_logic(store),
                      hold_conditions=build_hold_conditions(store), sentinels=build_sentinels(store),
                      phase_references=build_phase_references(logics), alarms=build_alarms(store) if _has(store, "ALARMS") else [],
                      history=build_history(store) if _has(store, "HISTORY") else [])
