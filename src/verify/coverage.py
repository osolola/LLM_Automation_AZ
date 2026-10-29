"""Counts and key values against eval/answer_key.yaml. Missing items and extra items are both errors."""

from __future__ import annotations

from pathlib import Path

import yaml

from src.schemas import EquipmentModule
from src.verify.report import VerifyReport
from src.verify.verbatim import collapse

DEFAULT_KEY = Path("eval/answer_key.yaml")


def load_key(path: Path = DEFAULT_KEY) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _un(s: str | None) -> str:
    return "\n".join(x.rstrip() for x in (s or "").replace('""', '"').replace("\r\n", "\n").split("\n")).strip()


def verify_coverage(module: EquipmentModule, key: dict) -> VerifyReport:
    r = VerifyReport()
    c = key["counts"]
    got = {
        "commands": len(module.commands), "alarms": len(module.alarms), "monitor_slots": len(module.monitors),
        "configured_monitors": sum(1 for m in module.monitors if m.configured), "fail_branches": len(module.fail_logic),
        "history_settings": len(module.history), "embedded_modules": len(module.embedded_modules),
    }
    for k, want in c.items():
        if k in got:
            r.check(got[k] == want, "coverage", f"count.{k}", str(want), str(got[k]))

    for name, want in key["metadata"].items():
        r.check(getattr(module.metadata, name) == want, "coverage", f"metadata.{name}", repr(want), repr(getattr(module.metadata, name)))
    r.check({int(k): v for k, v in key["enumeration"].items()} == module.enumeration, "coverage", "enumeration",
            str(key["enumeration"]), str(module.enumeration))

    by_cmd = {x.name: x for x in module.commands}
    for cname, ck in key["commands"].items():
        cmd = by_cmd.get(cname)
        if not r.check(cmd is not None, "coverage", f"commands.{cname}", "present", "missing"):
            continue
        r.check((cmd.block, cmd.enum_value) == (ck["block"], ck["enum_value"]), "coverage", f"commands.{cname}.block/enum",
                f"{ck['block']}/{ck['enum_value']}", f"{cmd.block}/{cmd.enum_value}")
        steps = {s.name: s for s in cmd.steps}
        want_steps = ck["steps"]
        r.check(set(steps) == set(want_steps), "coverage", f"commands.{cname}.steps", str(sorted(want_steps)), str(sorted(steps)))
        for sname, sk in want_steps.items():
            if sname in steps:
                have = [a.id for a in steps[sname].actions if a.id != "EXIT"]
                r.check(have == sk["actions"], "coverage", f"commands.{cname}.{sname}.actions", str(sk["actions"]), str(have))
        for apath, ak in ck.get("actions", {}).items():
            sname, aid = apath.split("/")
            act = next((a for a in steps[sname].actions if a.id == aid), None) if sname in steps else None
            if not r.check(act is not None, "coverage", f"commands.{cname}.{apath}", "present", "missing"):
                continue
            for f, want in ak.items():
                r.check(_un(getattr(act, f)) == _un(want), "coverage", f"commands.{cname}.{apath}.{f}", repr(want), repr(getattr(act, f)))
        trs = {t.name: t for t in cmd.transitions}
        for tname, tk in ck.get("transitions", {}).items():
            t = trs.get(tname)
            if r.check(t is not None, "coverage", f"commands.{cname}.transitions.{tname}", "present", "missing"):
                for f, want in tk.items():
                    r.check(_un(getattr(t, f)) == _un(want), "coverage", f"commands.{cname}.transitions.{tname}.{f}", repr(want), repr(getattr(t, f)))

    alarms = {a.parameter: a for a in module.alarms}
    r.check(set(alarms) == set(key["alarms"]), "coverage", "alarms", str(sorted(key["alarms"])), str(sorted(alarms)))
    for name, ak in key["alarms"].items():
        a = alarms.get(name)
        if a:
            for f, want in ak.items():
                have = getattr(a, f)
                r.check((have or None) == (want or None), "coverage", f"alarms.{name}.{f}", repr(want), repr(have))

    conf = {m.slot: m for m in module.monitors if m.configured}
    r.check(set(conf) == set(key["configured_monitors"]), "coverage", "configured_monitors", str(sorted(key["configured_monitors"])), str(sorted(conf)))
    for slot, mk in key["configured_monitors"].items():
        m = conf.get(slot)
        if m:
            r.check((m.kind, sorted(m.enabled_by)) == (mk["kind"], sorted(mk["enabled_by"])), "coverage", f"monitors.{slot}",
                    str(mk), f"{m.kind} {m.enabled_by}")

    want_fail = key["fail_branches"]
    ordered = sorted(module.fail_logic, key=lambda b: b.order)
    r.check([b.order for b in module.fail_logic] == list(range(1, len(module.fail_logic) + 1)), "coverage", "fail_logic.order",
            "1..n in list order", str([b.order for b in module.fail_logic]))
    for i, fk in enumerate(want_fail):
        b = ordered[i] if i < len(ordered) else None
        if r.check(b is not None, "coverage", f"fail_logic[{i}]", "present", "missing"):
            r.check(collapse(fk["condition_contains"]) in collapse(b.condition), "coverage", f"fail_logic[{i}].condition",
                    f"contains {fk['condition_contains']!r}", b.condition)
            if "reached_via_contains" in fk:
                r.check(any(collapse(fk["reached_via_contains"]) in collapse(v) for v in b.reached_via), "coverage",
                        f"fail_logic[{i}].reached_via", f"contains {fk['reached_via_contains']!r}", str(b.reached_via))
            r.check(collapse(b.fail_value) == collapse(fk["fail_value"]), "coverage", f"fail_logic[{i}].fail_value", fk["fail_value"], b.fail_value)

    hist = {h.parameter: h for h in module.history}
    r.check(set(hist) == set(key["history"]), "coverage", "history", str(sorted(key["history"])), str(sorted(hist)))
    for p, hk in key["history"].items():
        if p in hist:
            for f, want in hk.items():
                r.check(getattr(hist[p], f) == want, "coverage", f"history.{p}.{f}", str(want), str(getattr(hist[p], f)))
    emb = {e.name: e for e in module.embedded_modules}
    r.check(set(emb) == set(key["embedded_modules"]), "coverage", "embedded_modules", str(sorted(key["embedded_modules"])), str(sorted(emb)))
    for n, ek in key["embedded_modules"].items():
        if n in emb:
            for f, want in ek.items():
                r.check(getattr(emb[n], f) == want, "coverage", f"embedded_modules.{n}.{f}", want, getattr(emb[n], f))
    return r
