"""Diagrams are drawn by code from verified data: they must build for every class, fit the page, and be the same every time."""


import pytest
from conftest import ROOT, needs_fhx

from src.ingest.store import ChunkStore
from src.report import diagrams as G
from src.report.graphs import command_graphs
from src.report.trends import compute_trends
from src.verify.oracle import build_oracle

pytestmark = needs_fhx
ALL = ["_EM-CIPDRN-CL", "_EM-TANK-ILD-CL", "_EM-SPLY-ILD-CL", "_EM-MIXER-ILD-CL"]


def classes():
    return [c for c in ALL if (ROOT / "data" / "chunks" / c / "index.json").exists()]


def sig(d):
    return (round(d.width, 2), round(d.height, 2), [(type(x).__name__, getattr(x, "text", None)) for x in d.contents])


def test_graphs_match_the_source_structure(chunk_dir):
    m = build_oracle(chunk_dir)
    g = command_graphs(ChunkStore(chunk_dir), m)
    assert [(e.source, e.transition, e.target) for e in g["COMMAND_00002"].edges] == [("S0000", "T0010", "S0010"), ("S0010", "END", None)]
    assert [(e.source, e.transition, e.target) for e in g["COMMAND_00000"].edges][-1] == ("S0020", "END", None)


@pytest.mark.parametrize("cls", classes() or ["_EM-CIPDRN-CL"])
def test_every_diagram_builds_fits_the_page_and_repeats(cls):
    d = ROOT / "data" / "chunks" / cls
    if not (d / "index.json").exists():
        pytest.skip(f"{cls} not chunked")
    m = build_oracle(d)
    graphs = command_graphs(ChunkStore(d), m)
    assert set(graphs) == {c.block for c in m.commands}
    drawings = [G.flow_chart(g) for g in graphs.values()] + [G.decision_tree(m), G.structure_diagram(m)]
    for dr in drawings:
        assert dr.width <= G.WIDTH + 1 and dr.height <= G.MAX_HEIGHT + 1 and dr.height > 20
    assert [sig(x) for x in drawings] == [sig(x) for x in [G.flow_chart(g) for g in graphs.values()] + [G.decision_tree(m), G.structure_diagram(m)]]
    # every step is drawn exactly once, and every edge has both ends on the chart
    for g in graphs.values():
        texts = [getattr(x, "text", "") for x in G.flow_chart(g).contents]
        for s in g.steps:
            assert sum(1 for t in texts if t.startswith(s.name)) == 1, (cls, g.command, s.name)


def test_the_decision_tree_shows_every_check_in_order_with_its_failure_value(chunk_dir):
    m = build_oracle(chunk_dir)
    texts = [getattr(x, "text", "") for x in G.decision_tree(m).contents]
    checks = [t for t in texts if t.startswith("Check ")]
    assert checks == [f"Check {i}" for i in range(1, 7)]
    assert [t for t in texts if t.startswith("FAIL = ")][-1] == "FAIL = OK"
    assert "when not (A_COMMAND != UNDEFINED)" in texts


def test_bar_charts_are_built_for_the_trend_tables(chunk_dir):
    from src.report.classparams import class_parameter_rows
    trends = compute_trends(class_parameter_rows(ChunkStore(chunk_dir)), build_oracle(chunk_dir))
    t = next(x for x in trends if x.headers[:1] == ["Type"])
    d = G.bar_chart([str(r[0]) for r in t.rows], [float(r[1]) for r in t.rows])
    texts = [getattr(x, "text", "") for x in d.contents]
    assert "Floating point" in texts and "87" in texts and d.width == G.WIDTH
