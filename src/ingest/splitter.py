"""Split FHX text into keyword blocks while tracking string and comment state.

A brace counter that ignores string state breaks inside ``EXPRESSION="..."`` values, which contain
their own braces, ``IF/THEN/ELSE`` and ``(* comments *)``. Inside a string a doubled quote ``""`` is a
literal quote, never a close-then-open.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field


class ChunkerError(ValueError):
    """Raised when the FHX text cannot be split into balanced blocks."""


@dataclass(frozen=True)
class RawBlock:
    """One keyword block, with offsets back into the source text.

    ``raw`` is the full text including header and braces. ``body`` is the text inside the braces.
    Line numbers are 1-based and inclusive.
    """

    keyword: str
    name: str
    attrs: dict[str, str]
    body: str
    raw: str
    start_line: int
    end_line: int
    start: int = field(repr=False, default=0)
    end: int = field(repr=False, default=0)
    body_start: int = field(repr=False, default=0)
    body_end: int = field(repr=False, default=0)


_WORD_STOP = set(" \t\r\n{}=\"")
_ATTR_RE = re.compile(r'([A-Za-z_][\w$]*)=("(?:[^"]|"")*"|[^\s"]+)')
_COMMENT_OR_STRING = re.compile(r'"(?:[^"]|"")*"|/\*.*?\*/|\(\*.*?\*\)', re.DOTALL)


class _Scanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self._nl = [i for i, c in enumerate(text) if c == "\n"]

    def line(self, pos: int) -> int:
        return bisect.bisect_left(self._nl, pos) + 1

    def skip_ws_comments(self, i: int, end: int) -> int:
        t = self.text
        while i < end:
            c = t[i]
            if c.isspace():
                i += 1
            elif t.startswith("/*", i):
                j = t.find("*/", i + 2)
                if j < 0:
                    raise ChunkerError(f"Unterminated comment starting at line {self.line(i)}")
                i = j + 2
            elif t.startswith("(*", i):
                j = t.find("*)", i + 2)
                if j < 0:
                    raise ChunkerError(f"Unterminated comment starting at line {self.line(i)}")
                i = j + 2
            else:
                break
        return i

    def string_end(self, i: int) -> int:
        """Return the index just past the string that opens at ``i`` (text[i] == '"')."""
        t, j = self.text, i + 1
        while j < self.n:
            if t[j] == '"':
                if j + 1 < self.n and t[j + 1] == '"':
                    j += 2  # escaped quote
                    continue
                return j + 1
            j += 1
        raise ChunkerError(f"Unterminated string starting at line {self.line(i)}")

    def match_brace(self, i: int) -> int:
        """Return the index of the ``}`` matching the ``{`` at ``i``."""
        t, depth, j = self.text, 0, i
        while j < self.n:
            c = t[j]
            if c == '"':
                j = self.string_end(j)
                continue
            if t.startswith("/*", j):
                k = t.find("*/", j + 2)
                if k < 0:
                    raise ChunkerError(f"Unterminated comment starting at line {self.line(j)}")
                j = k + 2
                continue
            if t.startswith("(*", j):
                k = t.find("*)", j + 2)
                if k < 0:
                    raise ChunkerError(f"Unterminated comment starting at line {self.line(j)}")
                j = k + 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return j
                if depth < 0:
                    raise ChunkerError(f"Unbalanced '}}' at line {self.line(j)}")
            j += 1
        raise ChunkerError(f"Brace opened at line {self.line(i)} is never closed (depth != 0 at EOF)")

    def word(self, i: int) -> int:
        t, j = self.text, i
        while j < self.n and t[j] not in _WORD_STOP and not t.startswith("/*", j):
            j += 1
        return j

    def value_end(self, i: int) -> int:
        """End of a property value starting at ``i``: string(s), struct ``{...}`` or bare word."""
        t = self.text
        if t[i] == "{":
            return self.match_brace(i) + 1
        if t[i] == '"':
            j = self.string_end(i)
            while True:  # long strings are split into adjacent literals
                k = self.skip_ws_comments(j, self.n)
                if k < self.n and t[k] == '"':
                    j = self.string_end(k)
                else:
                    return j
        return self.word(i)


def split_blocks(text: str, start: int = 0, end: int | None = None, *, _sc: _Scanner | None = None) -> list[RawBlock]:
    """Split ``text[start:end]`` into its direct child blocks, skipping ``KEY=value`` properties.

    Args:
        text: Full decoded FHX text (LF line endings).
        start: First offset to scan.
        end: One past the last offset (default: end of text).

    Returns:
        Direct child blocks in source order.

    Raises:
        ChunkerError: On unbalanced braces, an unterminated string or comment, or a stray ``}``.
    """
    sc = _sc or _Scanner(text)
    end = sc.n if end is None else end
    blocks: list[RawBlock] = []
    i = sc.skip_ws_comments(start, end)
    while i < end:
        c = text[i]
        if c == "}":
            raise ChunkerError(f"Unbalanced '}}' at line {sc.line(i)}")
        if c == "{" or c == '"' or c == "=":
            raise ChunkerError(f"Unexpected {c!r} at line {sc.line(i)}")
        w_end = sc.word(i)
        keyword = text[i:w_end]
        j = sc.skip_ws_comments(w_end, end)
        if j < end and text[j] == "=":  # property: KEY=value
            j = sc.skip_ws_comments(j + 1, end)
            i = sc.skip_ws_comments(sc.value_end(j), end)
            continue
        # block header: KEYWORD [attr=value ...] {
        block_start = i
        while j < end and text[j] != "{":
            if text[j] == "}":
                raise ChunkerError(f"Unbalanced '}}' at line {sc.line(j)}")
            k = sc.word(j)
            if k == j:
                raise ChunkerError(f"Unparseable header for {keyword} at line {sc.line(j)}")
            k2 = sc.skip_ws_comments(k, end)
            if k2 < end and text[k2] == "=":
                k2 = sc.skip_ws_comments(k2 + 1, end)
                k = sc.value_end(k2)
            j = sc.skip_ws_comments(k, end)
        if j >= end:
            raise ChunkerError(f"Block {keyword} at line {sc.line(block_start)} has no body")
        close = sc.match_brace(j)
        header = _COMMENT_OR_STRING.sub(lambda m: m.group(0) if m.group(0).startswith('"') else " ", text[block_start:j])
        attrs = {m.group(1): m.group(2)[1:-1].replace('""', '"') if m.group(2).startswith('"') else m.group(2)
                 for m in _ATTR_RE.finditer(header[len(keyword):])}
        blocks.append(
            RawBlock(
                keyword=keyword,
                name=attrs.get("NAME", ""),
                attrs=attrs,
                body=text[j + 1 : close],
                raw=text[block_start : close + 1],
                start_line=sc.line(block_start),
                end_line=sc.line(close),
                start=block_start,
                end=close + 1,
                body_start=j + 1,
                body_end=close,
            )
        )
        i = sc.skip_ws_comments(close + 1, end)
    return blocks


def split_top_level(text: str) -> list[RawBlock]:
    """Split a whole FHX file into its top-level blocks."""
    return split_blocks(text)


def children(block: RawBlock, text: str) -> list[RawBlock]:
    """Direct child blocks of ``block`` (offsets and line numbers stay relative to the source ``text``)."""
    return split_blocks(text, block.body_start, block.body_end)


def line_start_in_string(text: str) -> list[bool]:
    """For each line of ``text``, whether that line begins inside a quoted string.

    Used by noise stripping so that lines inside ``EXPRESSION="..."`` are never touched.
    """
    flags = [False]
    in_str = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if in_str:
            if c == '"':
                if i + 1 < n and text[i + 1] == '"':
                    i += 2
                    continue
                in_str = False
            elif c == "\n":
                flags.append(True)
        else:
            if c == '"':
                in_str = True
            elif text.startswith("/*", i):
                j = text.find("*/", i + 2)
                j = n if j < 0 else j + 2
                flags.extend(False for _ in range(text.count("\n", i, j)))
                i = j
                continue
            elif c == "\n":
                flags.append(False)
        i += 1
    return flags


def string_literals(text: str) -> list[str]:
    """All quoted string literals in ``text`` (raw, with ``""`` left escaped), in order."""
    out: list[str] = []
    sc = _Scanner(text)
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            j = sc.string_end(i)
            out.append(text[i:j])
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            i += 1
    return out


def decode_string(lit: str) -> str:
    """Join adjacent quoted literals and unescape ``""``."""
    parts = [m.group(0)[1:-1].replace('""', '"') for m in re.finditer(r'"(?:[^"]|"")*"', lit)]
    return "".join(parts)


def read_props(block: RawBlock, text: str) -> dict[str, str]:
    """Direct ``KEY=value`` properties of ``block`` (strings decoded, structs left raw, last write wins)."""
    sc = _Scanner(text)
    props: dict[str, str] = {}
    i, end = sc.skip_ws_comments(block.body_start, block.body_end), block.body_end
    while i < end:
        w_end = sc.word(i)
        key = text[i:w_end]
        j = sc.skip_ws_comments(w_end, end)
        if j < end and text[j] == "=":
            j = sc.skip_ws_comments(j + 1, end)
            v_end = sc.value_end(j)
            raw = text[j:v_end]
            props[key] = decode_string(raw) if raw.startswith('"') else raw
            i = sc.skip_ws_comments(v_end, end)
        else:  # nested block: skip its header and body
            while j < end and text[j] != "{":
                k = sc.word(j)
                k2 = sc.skip_ws_comments(k, end)
                if k2 < end and text[k2] == "=":
                    k = sc.value_end(sc.skip_ws_comments(k2 + 1, end))
                j = sc.skip_ws_comments(max(k, j + 1), end)
            i = sc.skip_ws_comments(sc.match_brace(j) + 1, end)
    return props
