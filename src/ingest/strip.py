"""Remove positional noise (graphics coordinates, ids) before any model sees a block."""

from __future__ import annotations

import re

from src.ingest.splitter import line_start_in_string

_NOISE_RE = re.compile(
    r'^\s*(?:RECTANGLE=\s*\{[^{}]*\}|ID=\d+|HELP_ID=\d+|IMAGE="(?:[^"]|"")*")\s*$'
)


def strip_noise(text: str) -> tuple[str, int, list[int]]:
    """Drop whole-line ``RECTANGLE=``, ``ID=``, ``HELP_ID=`` and ``IMAGE=`` lines.

    A line is only removed if it begins outside a quoted string and matches in full, so nothing
    inside an ``EXPRESSION=`` or ``CONFIRM_EXPRESSION=`` value can be touched.

    Args:
        text: Chunk text (LF line endings).

    Returns:
        ``(stripped_text, chars_removed, kept)`` where ``kept[i]`` is the 0-based index in ``text``
        of the i-th surviving line.
    """
    lines = text.split("\n")
    in_str = line_start_in_string(text)
    kept: list[int] = []
    out: list[str] = []
    for idx, line in enumerate(lines):
        starts_in_string = in_str[idx] if idx < len(in_str) else False
        if not starts_in_string and _NOISE_RE.match(line):
            continue
        kept.append(idx)
        out.append(line)
    stripped = "\n".join(out)
    return stripped, len(text) - len(stripped), kept
