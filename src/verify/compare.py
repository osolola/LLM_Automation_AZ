"""Diff an extracted module against the code-built oracle. Any difference is a failure."""

from __future__ import annotations

import re
from typing import Any

from src.verify.report import VerifyReport

_KEYS = {"commands": "block", "steps": "name", "actions": "id", "transitions": "name", "alarms": "parameter",
         "monitors": "slot", "history": "parameter", "embedded_modules": "name", "fail_logic": "order",
         "logics": "name", "parameters": "name", "hold_conditions": "slot", "sentinels": "slot", "phase_references": "name"}
_FLAT_FIELDS = {"condition", "fail_value", "failure_text", "reached_via"}


def _scrub(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: _scrub(v) for k, v in o.items() if k != "provenance"}
    if isinstance(o, list):
        return [_scrub(x) for x in o]
    return o


def _strip_outer_parens(v: str) -> str:
    """Remove parentheses that wrap the whole string, e.g. ``(a=b)`` -> ``a=b`` but not ``(a)=(b)``."""
    while len(v) >= 2 and v[0] == "(" and v[-1] == ")":
        depth = 0
        for i, ch in enumerate(v):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(v) - 1:
                return v
        v = v[1:-1]
    return v


def _n(v: Any, flat: bool) -> Any:
    if v is None:
        return ""
    if isinstance(v, str):
        v = v.replace('""', '"')
        if flat:
            return _strip_outer_parens(re.sub(r"\s+", "", v))
        return "\n".join(x.rstrip() for x in v.replace("\r\n", "\n").split("\n")).strip()
    return v


def _diff(a: Any, b: Any, path: str, field: str, r: VerifyReport) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                r.check(False, "oracle", f"{path}.{k}", "present in both", "missing from " + ("extracted" if k not in a else "oracle"))
            else:
                _diff(a[k], b[k], f"{path}.{k}", k, r)
    elif isinstance(a, list) and isinstance(b, list) and a and isinstance(a[0], dict) and field in _KEYS:
        key = _KEYS[field]
        ka, kb = {str(x.get(key)): x for x in a}, {str(x.get(key)): x for x in b}
        r.check(set(ka) == set(kb), "oracle", f"{path}[{key}]", str(sorted(kb)), str(sorted(ka)))
        for k in ka.keys() & kb.keys():
            _diff(ka[k], kb[k], f"{path}[{key}={k}]", "", r)
    elif isinstance(a, list) and isinstance(b, list):
        flat = field in _FLAT_FIELDS
        r.check([_n(x, flat) for x in a] == [_n(x, flat) for x in b], "oracle", path, str(b), str(a))
    else:
        flat = field in _FLAT_FIELDS
        r.check(_n(a, flat) == _n(b, flat), "oracle", path, repr(b), repr(a))


def compare_to_oracle(module, oracle) -> VerifyReport:
    """Diff two specs of the same kind (equipment modules or phase classes)."""
    r = VerifyReport()
    ma, mb = _scrub(module.model_dump()), _scrub(oracle.model_dump())
    for m in (ma, mb):
        if "enumeration" in m:
            m["enumeration"] = {str(k): v for k, v in m["enumeration"].items()}
    _diff(ma, mb, "module", "", r)
    return r
