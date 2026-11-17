"""Minimal Structured Text IF/THEN/ELSE/ENDIF parser, used only to derive fail-logic ground truth in code."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_TOKEN = re.compile(
    r"""(?P<comment>\(\*.*?\*\))|(?P<str>"(?:[^"]|"")*")|(?P<tag>'[^']*')|(?P<kw>\b(?:IF|THEN|ELSE|ENDIF)\b)|(?P<semi>;)|(?P<other>.)""",
    re.DOTALL,
)


@dataclass
class If:
    condition: str
    then: list = field(default_factory=list)   # list of If | str (assignment statements)
    otherwise: list = field(default_factory=list)
    start: int = 0       # offset of the IF keyword in the parsed expression
    then_end: int = 0    # offset where the THEN part stops (at ELSE or ENDIF)


def _collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def parse_st(expression: str) -> list:
    """Parse ``expression`` into a list of statements (``If`` nodes and assignment strings)."""
    toks = [(m.lastgroup, m.group(0), m.start()) for m in _TOKEN.finditer(expression) if m.lastgroup != "comment"]
    pos = 0

    def block(stop: set[str]) -> list:
        nonlocal pos
        out: list = []
        buf: list[str] = []
        while pos < len(toks):
            kind, val, at = toks[pos]
            if kind == "kw" and val in stop:
                break
            if kind == "kw" and val == "IF":
                pos += 1
                cond: list[str] = []
                while toks[pos][:2] != ("kw", "THEN"):
                    cond.append(toks[pos][1])
                    pos += 1
                pos += 1
                node = If(_collapse("".join(cond)), start=at)
                node.then = block({"ELSE", "ENDIF"})
                node.then_end = toks[pos][2]
                if toks[pos][:2] == ("kw", "ELSE"):
                    pos += 1
                    node.otherwise = block({"ENDIF"})
                pos += 1  # ENDIF
                if pos < len(toks) and toks[pos][0] == "semi":
                    pos += 1
                out.append(node)
                continue
            pos += 1
            if kind == "semi":
                stmt = _collapse("".join(buf))
                if stmt:
                    out.append(stmt)
                buf = []
            else:
                buf.append(val)
        return out

    return block(set())


@dataclass(frozen=True)
class FailDialect:
    """How a class kind writes its failure: the assignment that sets the failure, and the one that stores its text."""

    assign: str   # regex matching the start of the failure-setting statement
    text: str     # prefix of the statement that stores the failure text


EM_DIALECT = FailDialect(assign=r"FAIL\s*:=", text="'^/FAILURE.CV'")
PHASE_DIALECT = FailDialect(assign=r"'/\+/FAIL_INDEX(?:\.CV)?'\s*:=", text="'^/FAILURE_SAVE.CV'")


def fail_branches(expression: str, dialect: FailDialect = EM_DIALECT) -> list[dict]:
    """Every IF that directly sets the failure, in source (evaluation) order, with enclosing conditions."""
    found: list[dict] = []

    def walk(stmts: list, via: list[str]) -> None:
        for s in stmts:
            if not isinstance(s, If):
                continue
            for part, label in ((s.then, "IF"), (s.otherwise, "ELSE")):
                direct = [x for x in part if isinstance(x, str)]
                fail = next((x for x in direct if re.match(dialect.assign, x)), None)
                if fail is not None and label == "IF":
                    text = next((x for x in direct if x.startswith(dialect.text)), "")
                    found.append({
                        "text": expression[s.start : s.then_end].rstrip(),
                        "condition": s.condition,
                        "fail_value": fail.split(":=", 1)[1].strip(),
                        "failure_text": text.split(":=", 1)[1].strip() if text else "",
                        "reached_via": list(via),
                    })
            # recurse after recording this node so pre-order == evaluation order
            walk([x for x in s.then if isinstance(x, If)], via + [f"IF {s.condition}"])
            walk([x for x in s.otherwise if isinstance(x, If)], via + [f"ELSE {s.condition}"])

    walk(parse_st(expression), [])
    return found
