"""Make any uploaded document searchable by the chat panel.

An equipment module or phase class export gets a full report, and its chat searches facts built from the verified data.
Anything else (an FHX of another kind, a Word file, a PDF, plain text, CSV ...) has no report, but you can still ask
questions about it: the file is cut into passages, each remembers where it came from (line numbers, paragraphs or a page),
and the same retrieval, answer and answer-checking code as the report chat then applies. Nothing here calls a model.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.chat.index import Fact

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log", ".yaml", ".yml", ".ini", ".cfg", ".html", ".htm", ".st", ".sql", ".py", ".rtf"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | {".fhx", ".docx", ".pdf"}
PASSAGE_LINES = 30
PASSAGE_CHARS = 1500
MAX_PASSAGES = 6000


class UnreadableDocument(ValueError):
    """The file could not be read as the type its extension claims."""


def _clip(s: str) -> str:
    return re.sub(r"[ \t]+", " ", s).strip()


def _line_windows(lines: list[str], label: str, first_line: int = 1) -> list[tuple[str, str, int, int]]:
    """(text, label, start, end) passages of consecutive lines. A passage ends at PASSAGE_LINES lines or PASSAGE_CHARS characters,
    whichever comes first, so nothing is cut off; one line longer than the limit is split. Blank lines are skipped."""
    out: list[tuple[str, str, int, int]] = []
    cur: list[str] = []
    start = last = first_line

    def flush() -> None:
        nonlocal cur
        if "".join(cur).strip():
            out.append(("\n".join(cur), label, start, last))
        cur = []

    for i, line in enumerate(lines):
        n = first_line + i
        for piece in [line[k: k + PASSAGE_CHARS] for k in range(0, len(line), PASSAGE_CHARS)] or [""]:
            if cur and (len(cur) >= PASSAGE_LINES or sum(len(x) + 1 for x in cur) + len(piece) > PASSAGE_CHARS):
                flush()
            if not cur:
                start = n
            cur.append(piece)
            last = n
    flush()
    return out


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "utf-16-le"):
        try:
            text = raw.decode(enc)
            if enc != "utf-16-le" or "\x00" not in text[:200]:
                return text
        except UnicodeError:
            continue
    return raw.decode("latin-1")


def _fhx_passages(path: Path) -> list[tuple[str, str, int, int]]:
    from src.ingest.decode import read_fhx
    from src.ingest.inspect import inspect_fhx

    text, _ = read_fhx(path)
    out: list[tuple[str, str, int, int]] = []
    ins = inspect_fhx(path)
    for b in ins.blocks:                                   # one short passage per top-level block, so "what is in this file" has an answer
        kids = ", ".join(f"{n} {k}" for k, n in b.child_counts.items())
        out.append((f"{b.keyword} {b.name}: category {b.category or '(none)'}; description {b.description or '(none)'}; lines {b.start_line} to {b.end_line}; "
                    f"{b.parameters} parameters declared; contains {kids or 'nothing'}. {b.note}", "block summary", b.start_line, b.end_line))
    return out + _line_windows(text.split("\n"), "lines")


def _docx_passages(path: Path) -> list[tuple[str, str, int, int]]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = Document(str(path))
        lines: list[str] = []
        for child in doc.element.body.iterchildren():          # document order, so a table follows the heading above it
            if child.tag.endswith("}p"):
                text = Paragraph(child, doc).text
                if text.strip():
                    lines.append(text)
            elif child.tag.endswith("}tbl"):
                lines += [" | ".join(c.text.strip() for c in row.cells) for row in Table(child, doc).rows]
    except Exception as exc:  # noqa: BLE001  (python-docx raises many types for a bad file)
        raise UnreadableDocument(f"not a readable Word document: {exc}") from exc
    return _line_windows(lines, "paragraphs")


def _pdf_passages(path: Path) -> list[tuple[str, str, int, int]]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        pages = [(p.extract_text() or "") for p in reader.pages]
    except Exception as exc:
        raise UnreadableDocument(f"not a readable PDF: {exc}") from exc
    out = []
    for n, t in enumerate(pages, 1):
        t = t.strip()
        for i in range(0, len(t), PASSAGE_CHARS):
            if t[i: i + PASSAGE_CHARS].strip():
                out.append((t[i: i + PASSAGE_CHARS], f"page {n}", n, n))
    return out


def read_passages(path: Path) -> list[tuple[str, str, int, int]]:
    """(text, label, start, end) passages of ``path``. ``label`` is how a citation names the place: 'lines', 'paragraphs', 'page 3'."""
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnreadableDocument(f"{ext or 'this'} files cannot be read; supported: " + ", ".join(sorted(SUPPORTED_EXTENSIONS)))
    try:
        if ext == ".fhx":
            return _fhx_passages(path)
        if ext == ".docx":
            return _docx_passages(path)
        if ext == ".pdf":
            return _pdf_passages(path)
        return _line_windows(_decode(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n").split("\n"), "lines")
    except UnreadableDocument:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise UnreadableDocument(f"could not read {path.name}: {exc}") from exc


def build_document_facts(path: Path, display_name: str | None = None) -> list[Fact]:
    """Every passage of the file as a citable fact (F1, F2 ...). Raises :class:`UnreadableDocument` if it is empty or unreadable."""
    name = display_name or path.name
    passages = read_passages(path)[:MAX_PASSAGES]
    if not passages:
        raise UnreadableDocument(f"{name} has no readable text")
    return [Fact(id=f"F{i}", kind="document", section=label, text=_clip(text), block_path=name, chunk_file=None, start_line=a, end_line=b)
            for i, (text, label, a, b) in enumerate(passages, 1)]
