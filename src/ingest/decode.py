"""Read FHX files. DeltaV exports UTF-16 little-endian with CRLF line endings."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_ENCODINGS = ("utf-16", "utf-16-le", "utf-8-sig")


@dataclass(frozen=True)
class DecodeInfo:
    """How the file was decoded."""

    encoding: str
    original_line_ending: str  # "CRLF", "LF" or "CR"


def read_fhx(path: Path) -> tuple[str, DecodeInfo]:
    """Decode an FHX file and normalize line endings to ``\\n``.

    Tries ``utf-16``, then ``utf-16-le``, then ``utf-8-sig`` and logs which worked.

    Args:
        path: File to read.

    Returns:
        The text (LF line endings) and a :class:`DecodeInfo` recording the original line ending.

    Raises:
        UnicodeError: If no encoding decodes the file.
    """
    raw = path.read_bytes()
    last: UnicodeError | None = None
    for enc in _ENCODINGS:
        try:
            text = raw.decode(enc)
        except UnicodeError as exc:
            last = exc
            continue
        if enc == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            # Python would have guessed native byte order for a BOM-less file; DeltaV uses LE.
            continue
        logger.info("Decoded %s as %s", path.name, enc)
        ending = "CRLF" if "\r\n" in text else ("CR" if "\r" in text else "LF")
        return text.replace("\r\n", "\n").replace("\r", "\n"), DecodeInfo(enc, ending)
    raise UnicodeError(f"Could not decode {path}: {last}")
