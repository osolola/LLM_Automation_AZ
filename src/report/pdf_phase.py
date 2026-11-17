"""The PDF report for a batch phase class, in the order of AZ's own phase specification (VF-306952-DDS-A5.2).

Same look as the equipment module report (contents page, colour key, numbered sections, tables, diagrams, trends) and the
same rule: every table, diagram and bullet is built by code from the verified data, so the same file always gives the
same document. Section order follows the AZ phase spec: Overview, Synchronization, Run / Hold / Stop / Abort / Restart
logic, Failure Conditions; then what the export adds (parameters, linked composites, class parameters).
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer
from reportlab.platypus.tableofcontents import TableOfContents

from src.report import diagrams as G
from src.report import palette as P
from src.report.classparams import ParamRow
from src.report.graphs import SfcGraph
from src.report.pdf import (
    BODY,
    H1,
    H2,
    H3,
    H4,
    NOTE,
    TITLE,
    WARN,
    _canvas_class,
    _class_parameters,
    _Doc,
    _flags_section,
    _narrative,
    _t,
    _trends_section,
    legend_table,
    linked_section,
    table,
)
from src.report.trends import Trend, compute_trends
from src.review.deterministic import is_message_only
from src.schemas import PhaseClass, SpecDraft

PHASE_DOC_ID = "VF-306952-DDS-A5.2 Rev A"

PHASE_LEGEND = [
    (P.RED, "Failure value (each distinct failure value has its own colour in the failure table and the decision tree)"),
    (P.GREEN, "Action that changes state; hold condition or sentinel monitor in use"),
    (P.GREY, "Action that only sets operator messages; hold condition not in use; library item nothing refers to"),
    (P.TEAL, "Phase input parameter; module class in the linked list"),
    (P.ORANGE, "Phase output parameter"),
    (P.AMBER, "Protected parameter (class parameters table)"),
    (P.BLUE, "History collection; question raised by code (review)"),
    (P.PURPLE, "Question raised by a model (review)"),
]
_LOGIC_NUMBER = {"RUN_LOGIC": "6.1.3", "HOLD_LOGIC": "6.1.4", "STOP_LOGIC": "6.1.5", "ABORT_LOGIC": "6.1.6", "RESTART_LOGIC": "6.1.7"}
_LOGIC_TITLE = {"RUN_LOGIC": "Run Logic", "HOLD_LOGIC": "Hold Logic", "STOP_LOGIC": "Stop Logic", "ABORT_LOGIC": "Abort Logic", "RESTART_LOGIC": "Restart Logic"}


def _section(draft: SpecDraft, number: str):
    return next((s for s in draft.sections if s.number == number), None)


def _bullets(draft: SpecDraft, number: str, title: str = "Explanation") -> list:
    sec = _section(draft, number)
    if sec is None:
        return []
    out: list = [Paragraph(title, H4)]
    if sec.needs_review:
        out.append(Paragraph("Part of this section did not pass every automated check. See Appendix A.", WARN))
    return out + _narrative(sec.sentences)


def _overview(p: PhaseClass, draft: SpecDraft) -> list:
    md = p.metadata
    return [Paragraph("6.1.1 Overview", H3),
            table(["Property", "Value"], [["Name", md.name], ["Description", md.description], ["Category", md.category], ["Phase partners (PARTNERS)", md.partners],
                                          ["Signature policy", md.electronic_signature_policy], ["Last modified by", md.last_modified_by],
                                          ["Last modified at", md.last_modified_at]], [2.0, 5.0]),
            Spacer(1, 4)] + _bullets(draft, "6.1.1")


def _sync(p: PhaseClass, draft: SpecDraft) -> list:
    out: list = [Paragraph("6.1.2 Synchronization", H3),
                 Paragraph("The export has no list of phase partners (the class states PARTNERS = " + str(p.metadata.partners) + "). What it does contain are the "
                           "phase classes that the logic compares the running phase against, listed here with the transition that names each one.", BODY)]
    if p.phase_references:
        out.append(table(["Phase class named in the logic", "Named in"], [[r.name, ", ".join(r.referenced_in)] for r in p.phase_references], [2.8, 4.2],
                         code_cols=(1,), row_colors=[P.GREEN if r.name == p.metadata.name else None for r in p.phase_references]))
        out.append(Paragraph("Green marks the phase being documented, which the shared hold logic also tests for.", NOTE))
    return out + _bullets(draft, "6.1.2")


def _flow_charts(graph: SfcGraph) -> list:
    """One or more flow-chart drawings, each with its caption, kept whole on a page."""
    note = ("Flow chart: green step changes state, grey step only sets operator messages, thick border is the start step; arrows are labelled with the "
            "transition that fires; arrows along the right edge skip ahead or loop back.")
    out: list = []
    for i, (caption, drawing) in enumerate(G.flow_charts(graph)):
        out += [KeepTogether([Paragraph(caption, H4) if caption else Spacer(1, 1), drawing, Paragraph(note if i == 0 else "(continued)", NOTE)]), Spacer(1, 4)]
    return out


def _logic(lg, number: str, draft: SpecDraft, graph: SfcGraph | None) -> list:
    acts = [(st, a) for st in lg.steps for a in st.actions]
    story: list = [Paragraph(f"{number} {_LOGIC_TITLE.get(lg.name, lg.name)}", H3),
                   Paragraph(f"{_t(lg.name)} ({_t(lg.description)}) is an instance of the composite {_t(lg.definition)}: {len(lg.steps)} steps, "
                             f"{len(acts)} actions, {len(lg.transitions)} transitions.", BODY)]
    if graph is not None and len(graph.steps) > 1:
        story += _flow_charts(graph)
    if acts:
        story += [table(["Step", "Action", "Action description", "Writes (expression)", "Waits until (confirm)", "Waits before (delay)"],
                        [[f"{st.name}\n{st.description}", a.id, a.description, a.expression, a.confirm_expression or "", a.delay_expression or ""] for st, a in acts],
                        [0.7, 0.5, 1.1, 2.3, 1.3, 1.1], code_cols=(3, 4, 5),
                        row_colors=[P.GREY if is_message_only(a.expression) else P.GREEN for _, a in acts]), Spacer(1, 3)]
    story.append(table(["Transition", "Description", "Fires when"], [[t.name, t.description, t.expression] for t in lg.transitions], [0.9, 1.9, 4.2], code_cols=(2,)))
    return story + [Spacer(1, 4)] + _bullets(draft, number)


def _failure(p: PhaseClass, draft: SpecDraft) -> list:
    fc = P.fail_colors([b.fail_value.strip("'").split(":")[-1] for b in p.fail_logic])
    used = [h for h in p.hold_conditions if h.configured]
    live = [x for x in p.sentinels if x.configured]
    head = [Paragraph("6.1.8 Failure Conditions", H3), Paragraph("Failure logic, in evaluation order (first match wins)", H4)]
    story: list = [] if p.fail_logic else head
    if p.fail_logic:
        story += [KeepTogether([*head, G.decision_tree(p), Paragraph("Decision tree: 'yes' leads to the failure value (coloured as in the table below); 'no' continues to the next check. "
                                                                     "Amber chips are enclosing conditions that must also hold.", NOTE)]), Spacer(1, 4),
                  Paragraph("Each row is only reached when every earlier check was false, and only when the enclosing conditions in 'Reached via' hold.", NOTE),
                  table(["#", "Reached via", "Condition", "Sets failure to", "Failure text"],
                        [[b.order, "\n".join(b.reached_via) or "(always evaluated first)", b.condition, b.fail_value, b.failure_text] for b in p.fail_logic],
                        [0.3, 2.0, 2.2, 1.3, 1.2], code_cols=(1, 2, 3, 4),
                        cell_colors={(3, i): fc[b.fail_value.strip("'").split(":")[-1]] for i, b in enumerate(p.fail_logic)})]
    if p.hold_conditions:
        story += [Paragraph("Hold conditions", H4),
                  Paragraph(f"{len(used)} of {len(p.hold_conditions)} hold conditions are in use (green). The others are the constant FALSE (grey).", BODY),
                  table(["Slot", "Description", "Condition"], [[h.slot, h.description or "", h.expression] for h in p.hold_conditions], [0.7, 1.8, 4.5], code_cols=(2,),
                        row_colors=[P.GREEN if h.configured else P.GREY for h in p.hold_conditions])]
    if live:
        story += [Paragraph("Sentinel monitors", H4),
                  table(["Slot", "Watches", "Condition reference", "Failed reference"], [[x.slot, x.monitored, x.condition_ref, x.failed_ref or ""] for x in live],
                        [0.7, 1.6, 2.5, 2.2], code_cols=(1, 2, 3), row_colors=[P.GREEN] * len(live))]
    return story + _bullets(draft, "6.1.8")


def _parameters(p: PhaseClass) -> list:
    color = {"INPUT": P.TEAL, "OUTPUT": P.ORANGE}
    return [Paragraph("6.1.9 Phase Parameters", H3),
            Paragraph(f"The {len(p.parameters)} parameters the phase declares for the batch system, as the export states them. Input parameters are teal and output parameters "
                      "orange.", BODY),
            table(["Parameter", "Type", "Direction", "Group", "Description"],
                  [[x.name, x.type, x.direction, x.group, x.description or ""] for x in p.parameters], [1.6, 1.6, 0.8, 0.9, 2.1],
                  row_colors=[color.get(x.direction) for x in p.parameters])]


def build_phase_pdf(draft: SpecDraft, phase: PhaseClass, out_path: Path, *, source_name: str = "", class_rows: list[ParamRow] | None = None,
                    non_class_instances: int | None = None, graphs: dict[str, SfcGraph] | None = None, linked: list | None = None,
                    templates: int = 0, trends: list[Trend] | None = None) -> Path:
    """Write the phase report. Identical input and ``DDS_FIXED_DATE`` give an identical file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = os.environ.get("DDS_FIXED_DATE") or f"{datetime.now():%d-%b-%Y}"
    doc = _Doc(str(out_path), invariant=1, pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch, topMargin=0.85 * inch, bottomMargin=0.9 * inch,
               title=f"DeltaV configuration report: {draft.module_name}")
    toc = TableOfContents()
    toc.levelStyles = [ParagraphStyle("t0", fontName="Helvetica-Bold", fontSize=10, leading=15, leftIndent=0),
                       ParagraphStyle("t1", fontName="Helvetica", fontSize=9.5, leading=14, leftIndent=14),
                       ParagraphStyle("t2", fontName="Helvetica", fontSize=9.5, leading=14, leftIndent=28)]
    models = "none wrote any text" if "explanation" in draft.model_versions else ", ".join(f"{k}: {v}" for k, v in draft.model_versions.items())
    story: list = [Paragraph("Table of Contents", TITLE), Spacer(1, 6), toc, Spacer(1, 14),
                   Paragraph("DRAFT for engineer review. Not approved, validated or final.", WARN),
                   Paragraph(f"Source: {_t(source_name)}. Models used: {_t(models)}. The tables, diagrams, explanation bullets and trends are all built by code from the "
                             "verified data, so the same file always gives the same document. Every bullet names its source in grey.", NOTE),
                   Spacer(1, 8), Paragraph("Colour key", H4), legend_table(PHASE_LEGEND),
                   PageBreak(), Paragraph("6. Phase Classes", H1),
                   Paragraph(f"6.1 {_t(phase.metadata.description)} ({_t(phase.metadata.name)})", H2),
                   KeepTogether([G.phase_structure_diagram(phase), Paragraph("Structure of the phase: its state logics, parameters and monitoring.", NOTE)]), Spacer(1, 6)]
    story += _overview(phase, draft) + _sync(phase, draft)
    by_name = {lg.name: lg for lg in phase.logics}
    for key in ("RUN_LOGIC", "HOLD_LOGIC", "STOP_LOGIC", "ABORT_LOGIC", "RESTART_LOGIC"):
        if key in by_name:
            story += _logic(by_name[key], _LOGIC_NUMBER[key], draft, (graphs or {}).get(key))
    story += _failure(phase, draft) + _parameters(phase)
    if linked:
        story += linked_section("6.1.10", linked, templates)
    if class_rows:
        story += _class_parameters(class_rows, non_class_instances, "6.1.11")
    story += _flags_section(draft)
    all_trends = trends if trends is not None else compute_trends(class_rows, phase)
    if all_trends:
        story += [PageBreak()] + _trends_section(all_trends)
    doc.multiBuild(story, canvasmaker=_canvas_class(source_name or draft.module_name, stamp, PHASE_DOC_ID))
    return out_path
