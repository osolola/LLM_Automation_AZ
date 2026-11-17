"""Stage 5: SpecDraft -> Word document an engineer can open and edit."""

from __future__ import annotations

from datetime import date
from itertools import groupby
from pathlib import Path
from typing import Literal

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from src.schemas import ReviewFlag, Section, Sentence, SpecDraft

# One place to change the look. The existing fhx2dds/DDS tables use a shaded header row and 10pt text.
STYLE = {"font": "Arial", "size_pt": 10, "header_fill": "BFBFBF", "border_color": "000000", "border_sz": "6"}
DOC_ID = "VF-306953-DDS-A2 Rev A"
DRAFT_BANNER = ("DRAFT for engineer review. This text was generated from the DeltaV configuration export and has not been "
                "approved or validated.")

ProvenanceMode = Literal["inline", "endnote"]


def _tag(s: Sentence) -> str:
    return "".join(f"[{p.block_path}]" for p in s.provenance)


def _set_cell_shading(cell, fill: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def _set_borders(table) -> None:
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), STYLE["border_sz"])
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), STYLE["border_color"])
        borders.append(el)
    tblPr.append(borders)


def _style_run(run, bold: bool = False) -> None:
    run.font.name = STYLE["font"]
    run._element.rPr.rFonts.set(qn("w:eastAsia"), STYLE["font"])
    run.font.size = Pt(STYLE["size_pt"])
    run.bold = bold


def _add_table(doc, headers: list[str], rows: list[list[str]], widths: list[float]):
    table = doc.add_table(rows=1, cols=len(headers))
    table.autofit = False
    _set_borders(table)
    for i, h in enumerate(headers):
        c = table.rows[0].cells[i]
        c.width = Inches(widths[i])
        _set_cell_shading(c, STYLE["header_fill"])
        _style_run(c.paragraphs[0].add_run(h), bold=True)
    # repeat the header row on each page
    trPr = table.rows[0]._tr.get_or_add_trPr()
    hdr = OxmlElement("w:tblHeader")
    hdr.set(qn("w:val"), "true")
    trPr.append(hdr)
    for row in rows:
        cells = table.add_row().cells
        for i, v in enumerate(row):
            cells[i].width = Inches(widths[i])
            _style_run(cells[i].paragraphs[0].add_run(v))
    return table


def _field(paragraph, instr: str) -> None:
    run = paragraph.add_run()
    for kind, text in (("begin", None), (None, instr), ("separate", None), (None, "1"), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        elif text == instr:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {instr} "
        else:
            el = OxmlElement("w:t")
            el.text = text
        run._r.append(el)
    _style_run(run)


def _header_footer(doc, fhx_name: str, instances: str | None, today: date) -> None:
    sec = doc.sections[0]
    p = sec.header.paragraphs[0]
    p.text = ""
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _style_run(p.add_run(DOC_ID))
    f = sec.footer.paragraphs[0]
    f.text = ""
    f.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _style_run(f.add_run("Page "))
    _field(f, "PAGE")
    _style_run(f.add_run(" of "))
    _field(f, "NUMPAGES")
    src = fhx_name + (f", {instances}" if instances else "")
    f2 = sec.footer.add_paragraph()
    f2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _style_run(f2.add_run(f"Generated {today.strftime('%d-%b-%Y')} by dds-pipeline from {src}"))


def _heading(doc, text: str, level: int):
    h = doc.add_heading(text, level=level)
    for r in h.runs:
        r.font.name = STYLE["font"]
        r.font.color.rgb = RGBColor(0, 0, 0)
    return h


def _body_paragraph(doc, text: str):
    p = doc.add_paragraph()
    _style_run(p.add_run(text))
    p.paragraph_format.space_after = Pt(6)
    return p


def _bullet(doc, text: str):
    """A bullet in the document's own 'List Bullet' style, or a '•' line if the style is missing (a merged fhx2dds file may lack it)."""
    try:
        p = doc.add_paragraph(style="List Bullet")
    except KeyError:
        p = doc.add_paragraph()
        text = "\u2022 " + text
    _style_run(p.add_run(text))
    p.paragraph_format.space_after = Pt(2)
    return p


def _add_section(doc, sec: Section, mode: ProvenanceMode) -> None:
    _heading(doc, f"{sec.number} {sec.heading}", 2)
    if sec.needs_review:
        p = _body_paragraph(doc, "Note: part of this section did not pass all automated checks. See the review flags in Appendix A.")
        p.runs[0].italic = True
    for _, group in groupby(sec.sentences, key=lambda s: s.paragraph):
        for s in group:
            _bullet(doc, s.text + (f" {_tag(s)}" if mode == "inline" else ""))
        doc.add_paragraph().paragraph_format.space_after = Pt(2)
    if mode == "endnote":
        _heading(doc, f"{sec.number} traceability", 3)
        rows = [[str(i), (s.text[:90] + "...") if len(s.text) > 90 else s.text, ", ".join(p.block_path for p in s.provenance)]
                for i, s in enumerate(sec.sentences, 1)]
        _add_table(doc, ["#", "Sentence", "Source"], rows, [0.4, 3.9, 2.7])


def _flag_rows(flags: list[ReviewFlag]) -> list[list[str]]:
    return [[f.id, f.category, f.question, ", ".join(p.block_path for p in f.provenance)] for f in flags]


def add_draft(doc, draft: SpecDraft, mode: ProvenanceMode = "endnote") -> None:
    """Append the draft's sections and Appendix A to ``doc``."""
    p = _body_paragraph(doc, DRAFT_BANNER)
    p.runs[0].bold = True
    for sec in sorted(draft.sections, key=lambda s: tuple(int(x) for x in s.number.split("."))):
        _add_section(doc, sec, mode)
    _heading(doc, "Appendix A: Review Flags", 2)
    if draft.flags:
        _body_paragraph(doc, "Each flag is a question for the reviewing engineer, not a finding.")
        _add_table(doc, ["ID", "Category", "Question", "Provenance"], _flag_rows(draft.flags), [1.1, 1.2, 3.1, 1.6])
    else:
        _body_paragraph(doc, "No review flags were raised.")


def build_docx(draft: SpecDraft, out_path: Path, *, fhx_name: str, instances: str | None = None,
               mode: ProvenanceMode = "endnote", merge_into: Path | None = None, today: date | None = None,
               title: str | None = None) -> tuple[Path, str]:
    """Write the document. Returns ``(path, notice)``; ``notice`` explains a merge fallback, else is empty."""
    notice = ""
    if merge_into is not None and merge_into.exists():
        doc = Document(str(merge_into))
        doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    else:
        if merge_into is not None:
            notice = f"{merge_into} not found: produced a standalone document instead."
        doc = Document()
        s = doc.sections[0]
        s.left_margin = s.right_margin = Inches(0.75)
        st = doc.styles["Normal"]
        st.font.name, st.font.size = STYLE["font"], Pt(STYLE["size_pt"])
        _heading(doc, title or f"Detailed Design Specification, Section 6: {draft.module_name}", 1)
    _header_footer(doc, fhx_name, instances, today or date.today())
    add_draft(doc, draft, mode)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path, notice
