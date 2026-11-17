"""Trends in the data: patterns and distributions worked out by code from the extracted data. No model, no guessing."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from src.report.classparams import ParamRow
from src.review.deterministic import is_message_only
from src.schemas import EquipmentModule

_TARGET = re.compile(r"'(\^?/[^']+)'\s*:=")
_FAMILY = re.compile(r"^([A-Z]+?)(\d{1,3})(?:_([A-Z]+))?$")


@dataclass
class Trend:
    heading: str
    findings: list[str]
    headers: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)


def _pct(n: int, total: int) -> str:
    return f"{100 * n / total:.0f}%" if total else "0%"


def _dist(counter: Counter, total: int) -> list[list]:
    return [[k or "(none)", n, _pct(n, total)] for k, n in counter.most_common()]


def parameter_trends(rows: list[ParamRow]) -> list[Trend]:
    total = len(rows)
    out: list[Trend] = []
    by_type = Counter(r.type for r in rows)
    by_cat = Counter(r.category for r in rows)
    by_conn = Counter(r.connection for r in rows)
    (t1, n1), (c1, m1) = by_type.most_common(1)[0], by_cat.most_common(1)[0]
    out.append(Trend("What kinds of parameters the class defines", [
        f"The class defines {total} parameters. The most common type is {t1} ({n1}, {_pct(n1, total)}) and the most common category is {c1} ({m1}, {_pct(m1, total)}).",
        f"{by_conn.get('Internal', 0)} parameters ({_pct(by_conn.get('Internal', 0), total)}) are plain internal parameters; "
        f"{sum(n for k, n in by_conn.items() if k != 'Internal')} have a restricted connection (input, output, read only or write only).",
    ], ["Type", "Count", "Share"], _dist(by_type, total)))
    out.append(Trend("", [], ["Category", "Count", "Share"], _dist(by_cat, total)))
    out.append(Trend("", [], ["Connection", "Count", "Share"], _dist(by_conn, total)))

    # numbered template families (OP001_VALUE, TP007_DESC, DEV3_ID ...)
    fam: dict[str, list[ParamRow]] = {}
    for r in rows:
        m = _FAMILY.match(r.name)
        if m and not r.name.startswith(("HM", "SM")):
            fam.setdefault(f"{m.group(1)}nnn" + (f"_{m.group(3)}" if m.group(3) else ""), []).append(r)
    big = {k: v for k, v in fam.items() if len(v) >= 8}
    in_fam = sum(len(v) for v in big.values())
    fam_rows = []
    for k, v in sorted(big.items(), key=lambda kv: -len(kv[1])):
        unused = sum(1 for r in v if r.value in ("Not Used", "0", "False", "") or r.value.startswith("Not Used"))
        fam_rows.append([k, len(v), f"{unused} of {len(v)}", v[0].value[:20] or "(empty)"])
    out.append(Trend("Numbered template slots", [
        f"{in_fam} of {total} class parameters ({_pct(in_fam, total)}) belong to numbered families such as operator, trend and report parameters "
        f"and device slots.",
        f"{sum(1 for r in rows if r.value == 'Not Used')} parameters ({_pct(sum(1 for r in rows if r.value == 'Not Used'), total)}) hold the placeholder 'Not Used' "
        "at class level; per-instance values replace them.",
    ], ["Family", "Parameters", "Default or empty at class level", "Typical class value"], fam_rows))

    flags = Counter()
    for r in rows:
        for f in ("Read-only", "Not editable", "Not configurable"):
            if f in r.notes:
                flags[f] += 1
    protected = sum(1 for r in rows if any(f in r.notes for f in ("Read-only", "Not editable", "Not configurable")))
    out.append(Trend("Protection", [
        f"{protected} parameters ({_pct(protected, total)}) carry at least one protection flag. "
        + ", ".join(f"{n} are {k.lower()}" for k, n in flags.most_common()) + "."],
        ["Flag", "Parameters"], [[k, n] for k, n in flags.most_common()]))
    return out


def module_trends(m: EquipmentModule) -> list[Trend]:
    out: list[Trend] = []
    # alarms
    pr = Counter(a.priority for a in m.alarms)
    out.append(Trend("Alarms", [
        f"{len(m.alarms)} alarms, {sum(a.enabled for a in m.alarms)} enabled and {sum(a.exposed for a in m.alarms)} exposed. "
        + (f"Each uses a different priority ({', '.join(pr)})." if len(pr) == len(m.alarms) else
           "Priorities: " + ", ".join(f"{k} ({n})" for k, n in pr.most_common()) + "."),
    ], ["Alarm", "Priority", "Type", "Exposed"], [[a.parameter, a.priority, a.alarm_type, "yes" if a.exposed else "no"] for a in m.alarms]))

    # history
    if m.history:
        same = len({(h.sample_period_seconds, h.record_at_least_every_minutes, h.compression_enabled, h.data_characteristic) for h in m.history}) == 1
        h0 = m.history[0]
        out.append(Trend("History collection", [
            f"{len(m.history)} parameters are historised ({', '.join(h.parameter for h in m.history)}). "
            + (f"All use the same settings: every {h0.sample_period_seconds} s, at least every {h0.record_at_least_every_minutes} min, "
               f"{'with' if h0.compression_enabled else 'without'} compression, {h0.data_characteristic.lower()} data." if same else "Their settings differ.")]))

    # commands
    rows, writes = [], Counter()
    all_actions = []
    for c in m.commands:
        acts = [a for s in c.steps for a in s.actions]
        all_actions += [(c.name, a) for a in acts]
        msg = sum(1 for a in acts if is_message_only(a.expression))
        rows.append([c.name, len(c.steps), len(acts), msg, sum(1 for a in acts if a.confirm_expression), sum(1 for a in acts if a.delay_expression), len(c.transitions)])
        for a in acts:
            writes.update(_TARGET.findall(a.expression))
    n_act, n_msg = len(all_actions), sum(1 for _, a in all_actions if is_message_only(a.expression))
    out.append(Trend("Command logic", [
        f"{len(m.commands)} commands contain {n_act} actions in total. {n_msg} of them ({_pct(n_msg, n_act)}) only set operator messages; "
        f"the other {n_act - n_msg} do more than set messages.",
    ], ["Command", "Steps", "Actions", "Message-only actions", "With a confirm condition", "With a delay", "Transitions"], rows))
    if len(m.commands) > 1:
        pairs = []
        for i, c1 in enumerate(m.commands):
            for c2 in m.commands[i + 1:]:
                a1 = {(s.name, a.id): a for s in c1.steps for a in s.actions if not is_message_only(a.expression)}
                a2 = {(s.name, a.id): a for s in c2.steps for a in s.actions if not is_message_only(a.expression)}
                same = [k for k in a1.keys() & a2.keys() if a1[k].expression == a2[k].expression and a1[k].description == a2[k].description]
                if same:
                    pairs.append([f"{c1.name} and {c2.name}", len(same), f"{_pct(len(same), max(len(a1), len(a2)))} of the larger command's state-changing actions"])
        if pairs:
            out.append(Trend("", [f"Repeated logic: {'; '.join(f'{p[0]} share {p[1]} identical state-changing actions' for p in pairs)}."],
                             ["Commands", "Identical actions", "Share"], pairs))
    top = writes.most_common(8)
    out.append(Trend("", ["The targets written most often by command logic:"], ["Target", "Times written"], [[k, n] for k, n in top]))

    # monitors
    conf = [x for x in m.monitors if x.configured]
    hold = sum(x.kind == "hold" for x in m.monitors)
    out.append(Trend("Monitors", [
        f"{len(conf)} of {len(m.monitors)} monitor slots ({_pct(len(conf), len(m.monitors))}) are in use ({', '.join(x.slot for x in conf)}); "
        f"{hold} are hold and {len(m.monitors) - hold} are sentinel slots. The in-use slots are enabled by "
        f"{', '.join(dict.fromkeys(n for x in conf for n in x.enabled_by))}."]))

    # fail logic
    fv = Counter(b.fail_value.strip("'").split(":")[-1] for b in m.fail_logic)
    depth = Counter(len(b.reached_via) for b in m.fail_logic)
    out.append(Trend("Failure logic", [
        f"{len(m.fail_logic)} checks are evaluated in order and only the first match sets the failure. The deepest check is nested {max(depth)} levels down. "
        f"Failure values used: " + ", ".join(f"{k} ({n}x)" for k, n in fv.most_common()) + ".",
    ], ["Failure value", "Checks"], [[k, n] for k, n in fv.most_common()]))
    return out


def phase_trends(ph) -> list[Trend]:
    """Trends for a phase class: how its logics, parameters, hold conditions and failure checks are built."""
    out: list[Trend] = []
    rows, writes, allacts = [], Counter(), []
    for lg in ph.logics:
        acts = [a for s in lg.steps for a in s.actions]
        allacts += acts
        rows.append([lg.name, len(lg.steps), len(acts), sum(1 for a in acts if is_message_only(a.expression)),
                     sum(1 for a in acts if a.confirm_expression), sum(1 for a in acts if a.delay_expression), len(lg.transitions)])
        for a in acts:
            writes.update(_TARGET.findall(a.expression))
    n_msg = sum(1 for a in allacts if is_message_only(a.expression))
    out.append(Trend("Phase logic", [
        f"{len(ph.logics)} state logics contain {len(allacts)} actions in total. {n_msg} of them ({_pct(n_msg, len(allacts))}) only set operator messages; "
        f"the other {len(allacts) - n_msg} do more than set messages.",
    ], ["Logic", "Steps", "Actions", "Message-only actions", "With a confirm condition", "With a delay", "Transitions"], rows))
    out.append(Trend("", [], ["Logic", "Actions"], [[r[0], r[2]] for r in rows]))
    top = writes.most_common(8)
    if top:
        out.append(Trend("", ["The targets written most often by the phase logic:"], ["Target", "Times written"], [[k, n] for k, n in top]))

    if ph.parameters:
        by_dir, by_type, by_group = Counter(x.direction for x in ph.parameters), Counter(x.type for x in ph.parameters), Counter(x.group for x in ph.parameters)
        out.append(Trend("Phase parameters", [
            f"{len(ph.parameters)} parameters: " + ", ".join(f"{n} {k.lower()}" for k, n in by_dir.most_common()) + ". "
            f"The most common type is {by_type.most_common(1)[0][0]} ({by_type.most_common(1)[0][1]}).",
            f"{sum(1 for x in ph.parameters if not x.description)} of them have no description in the export.",
        ], ["Type", "Parameters", "Share"], _dist(by_type, len(ph.parameters))))
        out.append(Trend("", [], ["Group", "Parameters", "Share"], _dist(by_group, len(ph.parameters))))

    used = [h for h in ph.hold_conditions if h.configured]
    live = [x for x in ph.sentinels if x.configured]
    out.append(Trend("Monitoring", [
        f"{len(used)} of {len(ph.hold_conditions)} hold conditions ({_pct(len(used), len(ph.hold_conditions))}) are in use"
        + (f" ({', '.join(h.slot for h in used)})" if used else "") + f"; {len(live)} sentinel monitors are linked"
        + (f" ({', '.join(x.monitored for x in live)})" if live else "") + ".",
    ]))
    if ph.fail_logic:
        fv = Counter(b.fail_value.strip("'").split(":")[-1] for b in ph.fail_logic)
        depth = Counter(len(b.reached_via) for b in ph.fail_logic)
        out.append(Trend("Failure logic", [
            f"{len(ph.fail_logic)} checks are evaluated in order and only the first match sets the failure. The deepest check is nested {max(depth)} levels down.",
        ], ["Failure value", "Checks"], [[k, n] for k, n in fv.most_common()]))
    return out


def compute_trends(rows: list[ParamRow] | None, module) -> list[Trend]:
    if module is not None and module.kind == "phase":
        return phase_trends(module)
    return (parameter_trends(rows) if rows else []) + (module_trends(module) if module else [])
