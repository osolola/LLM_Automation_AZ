"""The PDF report, laid out like the fhx2dds document: contents page, numbered 6.1.x sections with tables, and a final
summary of trends in the data.

Everything numeric or tabular here is built by code from the export (class parameters) or from the verified extraction
(commands, alarms, ...). Only the explanation paragraphs in 6.1.5 to 6.1.7 were written by a model.
"""

from __future__ import annotations

import re
from datetime import datetime
from itertools import groupby
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.platypus.tableofcontents import TableOfContents

from src.assemble.docx_builder import DOC_ID
from src.report.classparams import ParamRow
from src.report.trends import Trend, compute_trends
from src.schemas import EquipmentModule, Sentence, SpecDraft

GREY = colors.HexColor("#666666")
HEAD = colors.HexColor("#d9d9d9")
_ss = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=_ss["BodyText"], fontName="Helvetica", fontSize=9.5, leading=13, spaceAfter=4)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=7.5, leading=9.3, spaceAfter=0)
CELLB = ParagraphStyle("cellb", parent=CELL, fontName="Helvetica-Bold")
CODE = ParagraphStyle("code", parent=CELL, fontName="Courier", fontSize=6.5, leading=7.8, wordWrap="CJK")
NOTE = ParagraphStyle("note", parent=BODY, textColor=GREY, fontSize=8.5, leading=11)
WARN = ParagraphStyle("warn", parent=BODY, textColor=colors.HexColor("#8a1c1c"), fontName="Helvetica-Bold", fontSize=9)
H1 = ParagraphStyle("H1", parent=BODY, fontName="Helvetica-Bold", fontSize=12, leading=15, spaceBefore=6, spaceAfter=6)
H2 = ParagraphStyle("H2", parent=H1, fontSize=11, spaceBefore=4)
H3 = ParagraphStyle("H3", parent=H1, fontSize=10.5, spaceBefore=10, spaceAfter=4)
H4 = ParagraphStyle("H4", parent=H1, fontSize=9.5, spaceBefore=8, spaceAfter=3)
TITLE = ParagraphStyle("title", parent=H1, fontSize=13)
BULLET = ParagraphStyle("bullet", parent=BODY, leftIndent=14, bulletIndent=3, spaceAfter=2)

_RUN = re.compile(r"([=\-*#_])\1{9,}")
LEVEL = {"H1": 0, "H2": 1, "H3": 2}


def _t(s: object) -> str:
    """Escape for ReportLab. Long runs of decoration characters ('=====...') are shortened for display only."""
    text = _RUN.sub(lambda m: m.group(1) * 10, "" if s is None else str(s))
    return escape(text).replace("\n", "<br/>")


def para(s: object, style=CELL) -> Paragraph:
    return Paragraph(_t(s), style)


def table(headers: list[str], rows: list[list], widths: list[float], code_cols: tuple[int, ...] = ()) -> Table:
    data = [[Paragraph(_t(h), CELLB) for h in headers]]
    for r in rows:
        data.append([para(v, CODE if i in code_cols else CELL) for i, v in enumerate(r)])
    t = Table(data, colWidths=[w * inch for w in widths], repeatRows=1, splitInRow=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEAD), ("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    return t


class _Doc(SimpleDocTemplate):
    """Registers every H1 to H3 heading for the table of contents."""

    def afterFlowable(self, flowable) -> None:  # noqa: N802  (ReportLab hook name)
        if isinstance(flowable, Paragraph) and flowable.style.name in LEVEL:
            self.notify("TOCEntry", (LEVEL[flowable.style.name], flowable.getPlainText(), self.page))


def _canvas_class(source: str, stamp: str):
    class Numbered(canvas.Canvas):
        """Draws 'VF-... Rev A' at top right and 'Page N of M' plus the generated line at the bottom, as fhx2dds does."""

        def __init__(self, *a, **kw) -> None:
            super().__init__(*a, **kw)
            self._pages: list[dict] = []

        def showPage(self) -> None:  # noqa: N802
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int) -> None:
            w, _ = letter
            self.setFont("Helvetica", 8)
            self.setFillColor(GREY)
            self.drawRightString(w - 0.75 * inch, letter[1] - 0.5 * inch, DOC_ID)
            self.drawCentredString(w / 2, 0.55 * inch, f"Page {self._pageNumber} of {total}")
            self.drawCentredString(w / 2, 0.4 * inch, f"Generated {stamp} by dds-pipeline from {source}")

    return Numbered


# ---- sections ---------------------------------------------------------------------------------------------------

def _narrative(sentences: list[Sentence]) -> list:
    """One bullet per sentence, each followed by its source in grey; groups are separated by a little space."""
    out: list = []
    for _, grp in groupby(sentences, key=lambda s: s.paragraph):
        for s in grp:
            paths = [p.block_path for p in s.provenance]
            tag = _t(", ".join(paths if len(paths) <= 3 else [*paths[:2], f"+{len(paths) - 2} more"]))  # full list stays in the data
            out.append(Paragraph(f"{_t(s.text)} <font color='#888888' size='6.5'>[{tag}]</font>", BULLET, bulletText="•"))
        out.append(Spacer(1, 4))
    return out


def _paragraph_groups(sentences: list[Sentence]) -> list[list[Sentence]]:
    return [list(g) for _, g in groupby(sentences, key=lambda s: s.paragraph)]


def _lookup(rows: list[ParamRow] | None, name: str) -> str:
    return next((r.value for r in rows or [] if r.name == name), "")


def _class_sections(m: EquipmentModule, rows: list[ParamRow] | None, non_class: int | None) -> list:
    md = m.metadata
    story: list = [
        Paragraph("6.1.1 Device Assignments", H3),
        Paragraph("Per-instance device assignments (which unit and valve each instance uses) come from the instances file, which is not part of the "
                  "FHX export, so they are not listed here. The class defines these device slots and embeds this module:", BODY),
        table(["Device slot", "Class value"], [[r.name, r.value] for r in sorted(
            (r for r in rows or [] if re.fullmatch(r"DEV\d+_ID", r.name)), key=lambda r: int(r.name[3:-3]))], [2.0, 2.0]) if rows else Spacer(1, 1),
        Spacer(1, 6),
        table(["Embedded module", "Class", "Description", "Ownership"],
              [[e.name, e.module_class, e.description, e.ownership] for e in m.embedded_modules], [1.6, 1.6, 2.6, 1.2]),
        Paragraph("6.1.2 General Properties", H3),
        Paragraph("The general property values defined on the class. Per-instance values (instance names, per-unit displays) come from the instances file.", BODY),
        table(["Scope", "Description", "Scan Rate", "Primary Display", "Detail Display", "Faceplate Display"],
              [[f"Class {md.name}", md.description, md.period, md.primary_control_display or "(empty at class level)", md.detail_display, md.instrument_area_display]],
              [1.2, 1.5, 0.6, 1.2, 1.3, 1.2]),
        Paragraph("6.1.3 Instance Configurable Parameters", H3),
        Paragraph("The parameters that instances override, shown with their class-level defaults. The values here are placeholders; the real "
                  "per-instance values come from the instances file.", BODY),
    ]
    hist_rows = []
    for h in m.history:
        hist_rows.append([f"{h.parameter} (History Collection)",
                          f"COMPRESSION_ENABLED: {'T' if h.compression_enabled else 'F'}\nDATA_CHARACTERISTIC: {h.data_characteristic}\n"
                          f"DATA_REPRESENTATION: {h.data_representation}\nDEVIATION_LIMIT_FOR_COMPRESSION: {h.deviation_limit:g}\n"
                          f"ENABLED: {'T' if h.enabled else 'F'}\nRECORD_AT_LEAST_EVERY_MINUTES: {h.record_at_least_every_minutes}\n"
                          f"SAMPLE_PERIOD_SECONDS: {h.sample_period_seconds}"])
    cfg = [[n, f"CV: {_lookup(rows, n)}"] for n in ("DEV1_ID", "MY_TAG") if _lookup(rows, n)]
    story.append(table(["Parameter", "Class default"], cfg + hist_rows, [2.4, 4.6]))
    return story


def _class_parameters(rows: list[ParamRow], non_class: int | None) -> list:
    story: list = [Paragraph("6.1.4 Class Parameters", H3),
                   Paragraph(f"The table below lists every parameter defined on the class ({len(rows)} parameters) together with the class value of its "
                             "parameter instance. Category, connection and type come from the parameter definition; the value, history collection "
                             "(sample period / record-at-least interval) and exposure come from the parameter instance."
                             + (f" The {non_class} parameter instances that belong to embedded function blocks and modules, or are built in, are not class "
                                "parameters and are not listed." if non_class else ""), BODY),
                   table(["Parameter", "Type", "Category", "Connection", "Class Value", "History / Notes"],
                         [[r.name, r.type, r.category, r.connection, r.value, r.notes] for r in rows], [1.55, 0.95, 0.95, 0.85, 1.7, 1.0])]
    return story


def _commands_section(m: EquipmentModule, draft: SpecDraft) -> list:
    story: list = [Paragraph("6.1.5 Command Descriptions", H3)]
    sec = next((s for s in draft.sections if s.number == "6.1.5"), None)
    groups = _paragraph_groups(sec.sentences) if sec else []
    paired = len(groups) == len(m.commands)
    if sec is not None and sec.needs_review:
        story.append(Paragraph("Part of this section did not pass every automated check. See Appendix A.", WARN))
    for i, c in enumerate(m.commands):
        rows = [[f"{s.name}\n{s.description}", a.id, a.description, a.expression, a.confirm_expression or "", a.delay_expression or ""]
                for s in c.steps for a in s.actions]
        head = Paragraph(f"{c.name} (value {c.enum_value}, {c.block}, {'enabled' if c.enabled_default else 'disabled'} by default)", H4)
        story += [KeepTogether([head, Spacer(1, 2)]),
                  table(["Step", "Action", "Action description", "Writes (expression)", "Waits until (confirm)", "Waits before (delay)"], rows,
                        [0.7, 0.5, 1.1, 2.3, 1.3, 1.1], code_cols=(3, 4, 5)),
                  Spacer(1, 3),
                  table(["Transition", "Description", "Fires when"], [[t.name, t.description, t.expression] for t in c.transitions], [0.9, 1.9, 4.2], code_cols=(2,))]
        if paired:
            story += [Spacer(1, 4)] + _narrative(groups[i])
    if not paired and groups:
        story += [Paragraph("Explanation", H4)] + [p for g in groups for p in _narrative(g)]
    return story


def _failure_section(m: EquipmentModule, draft: SpecDraft) -> list:
    conf = [x for x in m.monitors if x.configured]
    hold = sum(x.kind == "hold" for x in m.monitors)
    story: list = [Paragraph("6.1.6 Failure and Alarm Behavior", H3), Paragraph("Alarms", H4),
                   table(["Alarm", "Priority", "Type", "Enabled", "Tied to", "Param 1", "Param 2", "Exposed"],
                         [[a.parameter, a.priority, a.alarm_type, "yes" if a.enabled else "no", a.alm_attr, a.param1 or "", a.param2 or "",
                           "yes" if a.exposed else "no"] for a in m.alarms], [0.9, 1.0, 1.0, 0.55, 0.9, 1.1, 1.1, 0.45], code_cols=(4, 5, 6)),
                   Paragraph("Monitors", H4),
                   Paragraph(f"The class has {hold} hold and {len(m.monitors) - hold} sentinel monitor slots. {len(conf)} are configured (enabled by command "
                             f"logic); the other {len(m.monitors) - len(conf)} are unused template slots.", BODY),
                   table(["Slot", "Kind", "Description", "Enabled by commands"], [[x.slot, x.kind, x.description or "", ", ".join(x.enabled_by)] for x in conf],
                         [0.9, 0.9, 3.2, 2.0]),
                   Paragraph("Failure logic, in evaluation order (first match wins)", H4),
                   Paragraph("Each row is only reached when every earlier check was false, and only when the enclosing conditions in 'Reached via' hold.", NOTE),
                   table(["#", "Reached via", "Condition", "Sets FAIL to", "Failure text"],
                         [[b.order, "\n".join(b.reached_via) or "(always evaluated first)", b.condition, b.fail_value, b.failure_text] for b in m.fail_logic],
                         [0.3, 2.0, 2.2, 1.3, 1.2], code_cols=(1, 2, 3, 4))]
    sec = next((s for s in draft.sections if s.number == "6.1.6"), None)
    if sec is not None:
        if sec.needs_review:
            story.append(Paragraph("Part of this section did not pass every automated check. See Appendix A.", WARN))
        story += [Paragraph("Explanation", H4)] + _narrative(sec.sentences)
    return story


def _overview_section(draft: SpecDraft) -> list:
    sec = next((s for s in draft.sections if s.number == "6.1.7"), None)
    if sec is None:
        return []
    return [Paragraph("6.1.7 Operation Overview", H3)] + _narrative(sec.sentences)


def _flags_section(draft: SpecDraft) -> list:
    out: list = [Paragraph("Appendix A. Questions for the reviewing engineer", H2),
                 Paragraph("These are questions, not findings. Some come from code rules, some from a second model; each says which.", NOTE)]
    if not draft.flags:
        return out + [Paragraph("No questions were raised.", BODY)]
    out.append(table(["ID", "Raised by", "Category", "Question", "Where"],
                     [[f.id, "code" if f.source == "code" else "model", f.category.replace("_", " "), f.question,
                       ", ".join(p.block_path for p in f.provenance[:4]) + (" ..." if len(f.provenance) > 4 else "")] for f in draft.flags],
                     [1.2, 0.6, 0.9, 3.1, 1.2]))
    return out


def _trends_section(trends: list[Trend]) -> list:
    story: list = [Paragraph("7. Summary: Trends in the Data", H1),
                   Paragraph("These figures and observations were worked out by code from the data in this document (the class parameter table and the "
                             "verified extraction). No model wrote them, so each number can be checked against the tables above. They describe "
                             "patterns in this one class definition; they do not say whether a pattern is intended.", NOTE)]
    for t in trends:
        block: list = []
        if t.heading:
            block.append(Paragraph(t.heading, H3))
        block += [Paragraph(_t(f), BULLET, bulletText="•") for f in t.findings]
        if t.rows:
            block += [Spacer(1, 3), table(t.headers, t.rows, _widths(t))]
        story += [KeepTogether(block[:3])] + block[3:] if len(block) > 3 else block
        story.append(Spacer(1, 4))
    return story


def _widths(t: Trend) -> list[float]:
    n = len(t.headers)
    first = 2.2 if n > 2 else 3.0
    return [first] + [(7.0 - first) / (n - 1)] * (n - 1)


def build_pdf(draft: SpecDraft, module: EquipmentModule | None, out_path: Path, *, source_name: str = "", snaps: int = 0,
              class_rows: list[ParamRow] | None = None, non_class_instances: int | None = None, trends: list[Trend] | None = None) -> Path:
    """Write the report. ``module`` and ``class_rows`` may be ``None`` (mock mode); the sections that need them are then left out."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%d-%b-%Y}"
    doc = _Doc(str(out_path), pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch, topMargin=0.85 * inch, bottomMargin=0.9 * inch,
               title=f"DeltaV configuration report: {draft.module_name}")
    toc = TableOfContents()
    toc.levelStyles = [ParagraphStyle("t0", fontName="Helvetica-Bold", fontSize=10, leading=15, leftIndent=0),
                       ParagraphStyle("t1", fontName="Helvetica", fontSize=9.5, leading=14, leftIndent=14),
                       ParagraphStyle("t2", fontName="Helvetica", fontSize=9.5, leading=14, leftIndent=28)]
    models = ", ".join(f"{k}: {v}" for k, v in draft.model_versions.items())
    story: list = [Paragraph("Table of Contents", TITLE), Spacer(1, 6), toc, Spacer(1, 14),
                   Paragraph("DRAFT for engineer review. Not approved, validated or final.", WARN),
                   Paragraph(f"Source: {_t(source_name)}. Models used: {_t(models)}."
                             + (f" {snaps} value(s) were replaced by the exact source text after a model near-copy (each is logged)." if snaps else "")
                             + " Tables are built by code from the export; only the explanation paragraphs in 6.1.5 to 6.1.7 were written by a model, and every "
                             "sentence there names its source in grey.", NOTE),
                   PageBreak(), Paragraph("6. Equipment Modules", H1),
                   Paragraph(f"6.1 {_t(module.metadata.description if module else draft.module_name)} ({_t(draft.module_name)})", H2)]
    if module is not None:
        story += _class_sections(module, class_rows, non_class_instances)
        if class_rows:
            story += _class_parameters(class_rows, non_class_instances)
        story += _commands_section(module, draft) + _failure_section(module, draft)
    else:
        story += [Paragraph("6.1.5 to 6.1.7", H3)] + [p for s in draft.sections for p in _narrative(s.sentences)]
    story += _overview_section(draft) if module is not None else []
    story += _flags_section(draft)
    all_trends = trends if trends is not None else compute_trends(class_rows, module)
    if all_trends:
        story += [PageBreak()] + _trends_section(all_trends)
    doc.multiBuild(story, canvasmaker=_canvas_class(source_name or draft.module_name, stamp))
    return out_path
