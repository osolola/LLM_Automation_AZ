"""Diagrams drawn by code (ReportLab graphics) from the verified data. Same data in, same drawing out."""

from __future__ import annotations

import math
import re

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors

from src.report import palette as P
from src.report.graphs import SfcGraph, StepNode
from src.schemas import EquipmentModule

WIDTH = 504.0          # 7 inches: the text width of the page
MAX_HEIGHT = 540.0     # a drawing taller than this is scaled down so it, its caption and its heading fit one page
INK = colors.HexColor("#222222")
LINE = colors.HexColor("#555555")


def _fit(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _wrap(text: str, n: int, max_lines: int) -> list[str]:
    words, lines, cur = re.sub(r"\s+", " ", text).strip().split(" "), [], ""
    for w in words:
        if len(cur) + len(w) + (1 if cur else 0) <= n:
            cur = f"{cur} {w}".strip()
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _fit(lines[-1] + "…", n)
    return [ln for ln in lines if ln]


def _arrow(d: Drawing, x1: float, y1: float, x2: float, y2: float, color=LINE, head: float = 4.5) -> None:
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=0.9))
    ang = math.atan2(y2 - y1, x2 - x1)
    d.add(Polygon([x2, y2, x2 - head * math.cos(ang - 0.45), y2 - head * math.sin(ang - 0.45),
                   x2 - head * math.cos(ang + 0.45), y2 - head * math.sin(ang + 0.45)], fillColor=color, strokeColor=color, strokeWidth=0.4))


def _label(d: Drawing, x: float, y: float, text: str, size: float = 6) -> None:
    w = len(text) * size * 0.52 + 4
    d.add(Rect(x - w / 2, y - 2, w, size + 3, fillColor=colors.white, strokeColor=None))
    d.add(String(x, y, text, fontName="Helvetica", fontSize=size, fillColor=INK, textAnchor="middle"))


def _fit_page(d: Drawing) -> Drawing:
    if d.height > MAX_HEIGHT:
        s = MAX_HEIGHT / d.height
        d.scale(s, s)
        d.width, d.height = d.width * s, d.height * s
    return d


# ---- B1: SFC flow chart (a command, or a phase logic) -------------------------------------------------------

BAND_LAYERS = 11       # a chart with more layers than this is cut into bands, each readable on one page


def _layers(g: SfcGraph) -> tuple[dict[str, int], set[tuple[str, str, str | None]]]:
    """Layer of every step (longest path from the start) and the set of back edges.

    Real SFCs loop (a re-entry step jumps back), so a depth-first walk from the start step finds the edges that point back
    up the chart; they are left out of the layering and drawn as loop-back arrows instead. For a graph without loops this
    is the plain longest-path layering.
    """
    names = [s.name for s in g.steps]
    out: dict[str, list[str]] = {n: [] for n in names}
    for e in g.edges:
        if e.target in out and e.source in out:
            out[e.source].append(e.target)
    start = next((s.name for s in g.steps if s.initial), names[0] if names else "")
    back: set[tuple[str, str, str | None]] = set()
    state: dict[str, int] = {}

    def dfs(root: str) -> None:
        stack = [(root, iter(sorted(set(out[root]))))]
        state[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
            elif state.get(nxt) == 1:
                back.add((node, nxt, None))
            elif nxt not in state:
                state[nxt] = 1
                stack.append((nxt, iter(sorted(set(out[nxt])))))

    for root in [start, *names]:
        if root in out and root not in state:
            dfs(root)
    back_pairs = {(a, b) for a, b, _ in back}
    layer = {n: 0 for n in names}
    for _ in range(len(names)):
        changed = False
        for e in g.edges:
            if e.target in layer and e.source in layer and (e.source, e.target) not in back_pairs and layer[e.target] < layer[e.source] + 1:
                layer[e.target] = layer[e.source] + 1
                changed = True
        if not changed:
            break
    return layer, back_pairs


def _draw_flow(g: SfcGraph, layer: dict[str, int], back_pairs: set, names: set[str] | None = None, fit: bool = True) -> Drawing:
    """Draw the steps in ``names`` (all by default). Edges that leave or enter the set become labelled stubs on the outer side of the step."""
    node_h, gap = 34.0, 20.0
    steps = {s.name: s for s in g.steps if names is None or s.name in names}
    base = min((layer[n] for n in steps), default=0)
    lay = {n: layer[n] - base for n in steps}
    n_layers = max(lay.values(), default=0) + 1
    edges = [e for e in g.edges if e.source in steps or (e.target in steps)]
    end_layer = n_layers if any(e.target is None and e.source in steps for e in edges) else None
    rows = n_layers + (1 if end_layer is not None else 0)
    by_layer: dict[int, list[str]] = {}
    for n in steps:
        by_layer.setdefault(lay[n], []).append(n)
    for ns in by_layer.values():
        ns.sort()
    # which side of its step a stub goes on: the outer side, so it never runs under a neighbouring box
    side = {n: ("R" if len(ns) > 1 and k == len(ns) - 1 else "L" if len(ns) > 1 else "R") for ns in by_layer.values() for k, n in enumerate(ns)}
    out_stub = [e for e in edges if e.source in steps and e.target not in steps and e.target is not None]
    in_stub = [e for e in edges if e.target in steps and e.source not in steps]
    left_pad = 70.0 if any(side[e.source] == "L" for e in out_stub) or any(side[e.target] == "L" for e in in_stub) else 0.0
    rails = sum(1 for e in edges if e.source in steps and e.target in steps and ((e.source, e.target) in back_pairs or lay[e.target] - lay[e.source] > 1))
    right_pad = 70.0 + 12 * rails + (60.0 if any(side[e.source] == "R" for e in out_stub) or any(side[e.target] == "R" for e in in_stub) else 0.0)
    avail = WIDTH - right_pad - left_pad
    widest = max((len(ns) for ns in by_layer.values()), default=1)
    node_w = min(132.0, avail / (widest + 1) - 6)
    H = 24 + rows * (node_h + gap)
    d = Drawing(WIDTH, H)

    def ytop(row: int) -> float:
        return H - 14 - row * (node_h + gap)

    pos: dict[str, tuple[float, float]] = {}
    for lv, ns in by_layer.items():
        for k, name in enumerate(ns):
            pos[name] = (left_pad + avail * (k + 1) / (len(ns) + 1) + 6, ytop(lv))
    if end_layer is not None:
        pos["END"] = (left_pad + avail / 2 + 6, ytop(end_layer))

    skip_k = 0
    used: dict[tuple[str, str], int] = {}
    for e in sorted(edges, key=lambda e: (e.source, e.transition, e.target or "")):
        tgt = e.target or "END"
        if e.source in steps and tgt in pos:
            sx, sy = pos[e.source]
            tx, ty = pos[tgt]
            back = (e.source, e.target) in back_pairs
            span = (end_layer if tgt == "END" else lay[tgt]) - lay[e.source]
            if span <= 1 and not back:
                _arrow(d, sx, sy - node_h, tx, ty)
                _label(d, (sx + tx) / 2 + (8 if sx == tx else 0), (sy - node_h + ty) / 2 - 3, e.transition)
            else:                                            # a shortcut or a loop back: route along the right-hand side
                skip_k += 1
                xr = WIDTH - 60 + 11 * skip_k
                d.add(Line(sx + node_w / 2, sy - node_h / 2, xr, sy - node_h / 2, strokeColor=LINE, strokeWidth=0.9))
                d.add(Line(xr, sy - node_h / 2, xr, ty - node_h / 2, strokeColor=LINE, strokeWidth=0.9))
                _arrow(d, xr, ty - node_h / 2, tx + node_w / 2, ty - node_h / 2)
                _label(d, xr, (sy + ty) / 2 - node_h / 2, e.transition)
        elif e.source in steps:                              # leaves this chart
            sx, sy = pos[e.source]
            k = used[(e.source, "x")] = used.get((e.source, "x"), 0) + 1
            y = sy - 7 - 9 * (k - 1)
            if side[e.source] == "R":
                _arrow(d, sx + node_w / 2, y, sx + node_w / 2 + 14, y, color=P.GREY_D)
                d.add(String(sx + node_w / 2 + 17, y - 2, _fit(f"{e.transition} to {e.target}", 20), fontName="Helvetica-Oblique", fontSize=5.8, fillColor=P.GREY_D))
            else:
                _arrow(d, sx - node_w / 2, y, sx - node_w / 2 - 14, y, color=P.GREY_D)
                d.add(String(sx - node_w / 2 - 17, y - 2, _fit(f"{e.transition} to {e.target}", 20), fontName="Helvetica-Oblique", fontSize=5.8,
                             fillColor=P.GREY_D, textAnchor="end"))
        elif tgt in pos:                                     # enters this chart
            tx, ty = pos[tgt]
            k = used[(tgt, "x")] = used.get((tgt, "x"), 0) + 1
            y = ty - 7 - 9 * (k - 1)
            if side[tgt] == "R":
                _arrow(d, tx + node_w / 2 + 14, y, tx + node_w / 2, y, color=P.GREY_D)
                d.add(String(tx + node_w / 2 + 17, y - 2, _fit(f"{e.transition} from {e.source}", 20), fontName="Helvetica-Oblique", fontSize=5.8, fillColor=P.GREY_D))
            else:
                _arrow(d, tx - node_w / 2 - 14, y, tx - node_w / 2, y, color=P.GREY_D)
                d.add(String(tx - node_w / 2 - 17, y - 2, _fit(f"{e.transition} from {e.source}", 20), fontName="Helvetica-Oblique", fontSize=5.8,
                             fillColor=P.GREY_D, textAnchor="end"))

    for name, (x, y) in pos.items():
        if name == "END":
            d.add(Rect(x - 26, y - 22, 52, 22, rx=11, ry=11, fillColor=P.GREY, strokeColor=P.GREY_D, strokeWidth=1))
            d.add(String(x, y - 14, "END", fontName="Helvetica-Bold", fontSize=8, fillColor=INK, textAnchor="middle"))
            continue
        st: StepNode = steps[name]
        fill = P.GREY if st.actions and st.message_only == st.actions else P.GREEN
        d.add(Rect(x - node_w / 2, y - node_h, node_w, node_h, rx=4, ry=4, fillColor=fill, strokeColor=INK, strokeWidth=2.0 if st.initial else 0.8))
        d.add(String(x, y - 10, f"{st.name}{'  (start)' if st.initial else ''}", fontName="Helvetica-Bold", fontSize=7.5, fillColor=INK, textAnchor="middle"))
        d.add(String(x, y - 19.5, _fit(st.description, max(14, int(node_w / 4.3))), fontName="Helvetica", fontSize=6.5, fillColor=INK, textAnchor="middle"))
        d.add(String(x, y - 28.5, f"{st.actions} action{'s' if st.actions != 1 else ''}" + (f", {st.message_only} only set messages" if st.message_only else ""),
                     fontName="Helvetica", fontSize=5.8, fillColor=P.GREY_D, textAnchor="middle"))
    return _fit_page(d) if fit else d


def flow_chart(g: SfcGraph) -> Drawing:
    """The whole chart in one drawing, scaled to fit a page. Green box: the step changes state; grey: it only sets messages."""
    layer, back = _layers(g)
    return _draw_flow(g, layer, back)


def flow_charts(g: SfcGraph, band: int = BAND_LAYERS) -> list[tuple[str, Drawing]]:
    """The chart as one drawing if it is short, otherwise cut into bands of ``band`` layers, each readable on a page.

    Returns ``(caption, drawing)`` pairs. A transition that crosses a cut is drawn as a labelled stub at both ends.
    """
    layer, back = _layers(g)
    n = max(layer.values(), default=0) + 1
    if n <= band:
        return [("", _draw_flow(g, layer, back))]
    out = []
    for i, lo in enumerate(range(0, n, band)):
        names = {s for s, v in layer.items() if lo <= v < lo + band}
        if not names:
            continue
        ordered = sorted(names)
        out.append((f"Part {len(out) + 1}: steps {ordered[0]} to {ordered[-1]}", _draw_flow(g, layer, back, names)))
    total = len(out)
    return [(f"{c} (of {total})", d) for c, d in out]


# ---- B2: failure-logic decision tree ------------------------------------------------------------------------

def _gates(branches, i: int) -> list[str]:
    """Enclosing conditions of branch i that are not simply 'the earlier checks were false' (those are the 'no' arrows)."""
    checks = {re.sub(r"\s+", "", b.condition) for b in branches[:i]}
    out = []
    for v in branches[i].reached_via:
        kind, cond = ("IF", v[3:]) if v.startswith("IF ") else ("ELSE", v[5:])
        if kind == "ELSE" and re.sub(r"\s+", "", cond) in checks:
            continue
        prev = branches[i - 1].reached_via if i else []
        if v in prev:
            continue                                      # already shown for the previous check
        out.append(("when " if kind == "IF" else "when not ") + _fit(re.sub(r"\s+", " ", cond).strip(), 70))
    return out


def decision_tree(m: EquipmentModule) -> Drawing:
    """The failure checks in evaluation order: 'yes' goes right to the failure value, 'no' goes down to the next check."""
    bs = sorted(m.fail_logic, key=lambda b: b.order)
    fc = P.fail_colors([b.fail_value.strip("'").split(":")[-1] for b in bs])
    fcd = P.fail_colors([b.fail_value.strip("'").split(":")[-1] for b in bs], strong=True)
    box_w, box_h, out_w, gate_h = 290.0, 34.0, 150.0, 13.0
    items = [(b, _gates(bs, i)) for i, b in enumerate(bs)]
    H = 20 + sum(box_h + 20 + gate_h * len(g) for _, g in items)
    d = Drawing(WIDTH, H)
    y = H - 10
    x0 = 18.0
    for k, (b, gates) in enumerate(items):
        for gtext in gates:
            d.add(Rect(x0 + 6, y - gate_h + 2, box_w - 12, gate_h - 2, rx=6, ry=6, fillColor=P.AMBER, strokeColor=P.GREY_D, strokeWidth=0.5))
            d.add(String(x0 + box_w / 2, y - gate_h + 5.5, gtext, fontName="Helvetica-Oblique", fontSize=6, fillColor=INK, textAnchor="middle"))
            y -= gate_h
        top = y
        d.add(Rect(x0, top - box_h, box_w, box_h, rx=4, ry=4, fillColor=colors.white, strokeColor=INK, strokeWidth=0.9))
        d.add(String(x0 + 5, top - 9, f"Check {b.order}", fontName="Helvetica-Bold", fontSize=7, fillColor=INK))
        for j, ln in enumerate(_wrap(re.sub(r"\s+", " ", b.condition), 66, 2)):
            d.add(String(x0 + 5, top - 19 - 8 * j, ln, fontName="Courier", fontSize=6, fillColor=INK))
        label = b.fail_value.strip("'").split(":")[-1]
        ox = x0 + box_w + 40
        _arrow(d, x0 + box_w, top - box_h / 2, ox, top - box_h / 2, color=fcd[label])
        _label(d, x0 + box_w + 20, top - box_h / 2 + 2, "yes")
        d.add(Rect(ox, top - box_h + 3, out_w, box_h - 6, rx=7, ry=7, fillColor=fc[label], strokeColor=fcd[label], strokeWidth=1))
        d.add(String(ox + out_w / 2, top - 14, f"FAIL = {label}", fontName="Helvetica-Bold", fontSize=7, fillColor=INK, textAnchor="middle"))
        d.add(String(ox + out_w / 2, top - 24, _fit("text: " + (re.sub(r"\s+", " ", b.failure_text) or "cleared"), 34), fontName="Courier", fontSize=5.5,
                     fillColor=INK, textAnchor="middle"))
        if k < len(items) - 1:
            _arrow(d, x0 + box_w / 2, top - box_h, x0 + box_w / 2, top - box_h - 20 + 0, color=LINE)
            _label(d, x0 + box_w / 2 + 14, top - box_h - 12, "no")
        y = top - box_h - 20
    return _fit_page(d)


# ---- B3: module structure diagram ---------------------------------------------------------------------------

def structure_diagram(m: EquipmentModule) -> Drawing:
    """The class in the middle; its commands, embedded modules, alarms and monitors in use around it."""
    md = m.metadata
    conf = [x for x in m.monitors if x.configured]
    cols = 4
    cmd_rows = math.ceil(len(m.commands) / cols)
    emb_rows = math.ceil(len(m.embedded_modules) / cols) if m.embedded_modules else 1
    H = 70 + cmd_rows * 24 + 52 + emb_rows * 24 + 60
    d = Drawing(WIDTH, H)
    cw = (WIDTH - 20 - (cols - 1) * 6) / cols

    def frame(x, y_top, w, h, title, color):
        d.add(Rect(x, y_top - h, w, h, rx=5, ry=5, fillColor=colors.white, strokeColor=color, strokeWidth=1.2))
        d.add(String(x + 6, y_top - 10, title, fontName="Helvetica-Bold", fontSize=7.5, fillColor=INK))

    # commands (top)
    ch = 20 + cmd_rows * 24
    frame(10, H - 6, WIDTH - 20, ch, f"Commands ({len(m.commands)})", P.GREEN_D)
    for i, c in enumerate(m.commands):
        r, k = divmod(i, cols)
        x, y = 10 + 8 + k * (cw + 6) - k * 1.5, H - 6 - 18 - r * 24 - 20
        d.add(Rect(x, y, cw - 2, 20, rx=3, ry=3, fillColor=P.GREEN, strokeColor=P.GREEN_D, strokeWidth=0.6))
        d.add(String(x + (cw - 2) / 2, y + 7, _fit(f"{c.enum_value}  {c.name}", 24), fontName="Helvetica", fontSize=6.8, fillColor=INK, textAnchor="middle"))
    # class (centre)
    cy_top = H - 6 - ch - 18
    d.add(Rect(WIDTH / 2 - 120, cy_top - 34, 240, 34, rx=6, ry=6, fillColor=P.BLUE, strokeColor=P.BLUE_D, strokeWidth=1.6))
    d.add(String(WIDTH / 2, cy_top - 14, md.name, fontName="Helvetica-Bold", fontSize=9, fillColor=INK, textAnchor="middle"))
    d.add(String(WIDTH / 2, cy_top - 26, _fit(md.description, 52), fontName="Helvetica", fontSize=6.8, fillColor=INK, textAnchor="middle"))
    d.add(Line(WIDTH / 2, cy_top, WIDTH / 2, H - 6 - ch, strokeColor=LINE, strokeWidth=1))
    # embedded modules (bottom left) and alarms / monitors (bottom right)
    by_top = cy_top - 34 - 18
    d.add(Line(WIDTH / 2, cy_top - 34, WIDTH / 2, by_top, strokeColor=LINE, strokeWidth=1))
    left_w = WIDTH * 0.58
    eh = 20 + emb_rows * 24
    frame(10, by_top, left_w - 14, eh, f"Embedded modules ({len(m.embedded_modules)})", P.TEAL_D)
    ec = 2 if left_w < 320 else 3
    ew = (left_w - 14 - 16 - (ec - 1) * 4) / ec
    for i, e in enumerate(m.embedded_modules):
        r, k = divmod(i, ec)
        x, y = 18 + k * (ew + 4), by_top - 18 - r * 24 - 20
        d.add(Rect(x, y, ew, 20, rx=3, ry=3, fillColor=P.TEAL, strokeColor=P.TEAL_D, strokeWidth=0.6))
        d.add(String(x + ew / 2, y + 11.5, _fit(e.name, 22), fontName="Helvetica-Bold", fontSize=6.4, fillColor=INK, textAnchor="middle"))
        d.add(String(x + ew / 2, y + 4, _fit(e.module_class, 26), fontName="Helvetica", fontSize=5.6, fillColor=P.GREY_D, textAnchor="middle"))
    rx0, rw = 10 + left_w, WIDTH - 20 - left_w
    ah = 20 + len(m.alarms) * 13 + 24
    frame(rx0, by_top, rw, ah, f"Alarms ({len(m.alarms)})", P.RED_D)
    for i, a in enumerate(m.alarms):
        y = by_top - 18 - i * 13 - 11
        d.add(Rect(rx0 + 8, y, rw - 16, 11, rx=3, ry=3, fillColor=P.PRIORITY.get(a.priority, P.GREY), strokeColor=P.PRIORITY_D.get(a.priority, P.GREY_D), strokeWidth=0.5))
        d.add(String(rx0 + 12, y + 3, _fit(f"{a.parameter}  ({a.priority})", 34), fontName="Helvetica", fontSize=6.2, fillColor=INK))
    my = by_top - 18 - len(m.alarms) * 13 - 6
    d.add(String(rx0 + 8, my - 8, f"Monitors in use: {len(conf)} of {len(m.monitors)}", fontName="Helvetica-Bold", fontSize=6.8, fillColor=P.GREEN_D))
    return _fit_page(d)


# ---- phase structure diagram ---------------------------------------------------------------------------------

_LOGIC_COLOR = {"RUN_LOGIC": (P.GREEN, P.GREEN_D), "HOLD_LOGIC": (P.AMBER, P.ORANGE_D), "ABORT_LOGIC": (P.RED, P.RED_D),
                "STOP_LOGIC": (P.GREY, P.GREY_D), "RESTART_LOGIC": (P.GREY, P.GREY_D)}


def phase_structure_diagram(p) -> Drawing:
    """The phase in the middle; its five state logics above it, its parameters and its monitoring below."""
    md = p.metadata
    n_logic = max(len(p.logics), 1)
    cols = min(5, n_logic)
    cw = (WIDTH - 20 - (cols - 1) * 6) / cols
    ins = [x for x in p.parameters if x.direction == "INPUT"]
    outs = [x for x in p.parameters if x.direction != "INPUT"]
    prow = math.ceil(max(len(ins), len(outs), 1) / 2)
    H = 20 + 44 + 40 + 24 + 22 + prow * 12 + 20
    d = Drawing(WIDTH, H)

    def frame(x, y_top, w, h, title, color):
        d.add(Rect(x, y_top - h, w, h, rx=5, ry=5, fillColor=colors.white, strokeColor=color, strokeWidth=1.2))
        d.add(String(x + 6, y_top - 10, title, fontName="Helvetica-Bold", fontSize=7.5, fillColor=INK))

    top = H - 6
    frame(10, top, WIDTH - 20, 52, f"State logics ({len(p.logics)})", P.GREEN_D)
    for i, lg in enumerate(p.logics):
        fill, edge = _LOGIC_COLOR.get(lg.name, (P.GREY, P.GREY_D))
        x, y = 18 + i * (cw + 6) - i * 2.4, top - 18 - 26
        d.add(Rect(x, y, cw - 2, 26, rx=3, ry=3, fillColor=fill, strokeColor=edge, strokeWidth=0.8))
        d.add(String(x + (cw - 2) / 2, y + 15, _fit(lg.name.replace("_LOGIC", ""), 14), fontName="Helvetica-Bold", fontSize=7, fillColor=INK, textAnchor="middle"))
        d.add(String(x + (cw - 2) / 2, y + 5, f"{len(lg.steps)} step{'s' if len(lg.steps) != 1 else ''}, {sum(len(s.actions) for s in lg.steps)} action{'s' if sum(len(s.actions) for s in lg.steps) != 1 else ''}", fontName="Helvetica", fontSize=5.6,
                     fillColor=P.GREY_D, textAnchor="middle"))
    cy = top - 52 - 18
    d.add(Line(WIDTH / 2, top - 52, WIDTH / 2, cy, strokeColor=LINE, strokeWidth=1))
    d.add(Rect(WIDTH / 2 - 130, cy - 34, 260, 34, rx=6, ry=6, fillColor=P.BLUE, strokeColor=P.BLUE_D, strokeWidth=1.6))
    d.add(String(WIDTH / 2, cy - 14, md.name, fontName="Helvetica-Bold", fontSize=9, fillColor=INK, textAnchor="middle"))
    d.add(String(WIDTH / 2, cy - 26, _fit(md.description, 56), fontName="Helvetica", fontSize=6.8, fillColor=INK, textAnchor="middle"))
    by = cy - 34 - 18
    d.add(Line(WIDTH / 2, cy - 34, WIDTH / 2, by, strokeColor=LINE, strokeWidth=1))
    lw = WIDTH * 0.62
    bh = 22 + prow * 12 + 6
    frame(10, by, lw - 14, bh, f"Parameters ({len(p.parameters)}): {len(ins)} input, {len(outs)} output", P.TEAL_D)
    for col, (items, fill, edge) in enumerate(((ins, P.TEAL, P.TEAL_D), (outs, P.ORANGE, P.ORANGE_D))):
        for i, x in enumerate(items[: prow * 2]):
            r, k = divmod(i, 2)
            w = (lw - 14 - 16) / 4 - 2
            xx = 16 + col * (lw - 14) / 2 + k * (w + 3)
            yy = by - 18 - r * 12 - 10
            d.add(Rect(xx, yy, w, 10, rx=2, ry=2, fillColor=fill, strokeColor=edge, strokeWidth=0.4))
            d.add(String(xx + w / 2, yy + 3, _fit(x.name, 20), fontName="Helvetica", fontSize=5.2, fillColor=INK, textAnchor="middle"))
    used = sum(h.configured for h in p.hold_conditions)
    live = sum(x.configured for x in p.sentinels)
    rx0, rw = 10 + lw, WIDTH - 20 - lw
    frame(rx0, by, rw, bh, "Monitoring", P.RED_D)
    for i, line in enumerate((f"Failure checks: {len(p.fail_logic)}", f"Hold conditions in use: {used} of {len(p.hold_conditions)}",
                              f"Sentinels linked: {live}", f"Phases named in logic: {len(p.phase_references)}")):
        d.add(String(rx0 + 8, by - 22 - i * 11, line, fontName="Helvetica", fontSize=6.6, fillColor=INK))
    return _fit_page(d)


# ---- B4: bar charts -----------------------------------------------------------------------------------------

def bar_chart(labels: list[str], values: list[float], title: str = "") -> Drawing:
    """Horizontal bars, one colour per bar from the fixed palette, with the value at the end of each bar."""
    n = len(labels)
    row, left, right = 16.0, 170.0, 40.0
    H = 22 + n * row
    d = Drawing(WIDTH, H)
    if title:
        d.add(String(0, H - 11, title, fontName="Helvetica-Bold", fontSize=7.5, fillColor=INK))
    top = max(values) if values else 1
    for i, (lab, v) in enumerate(zip(labels, values)):
        y = H - 22 - i * row
        w = (WIDTH - left - right) * (v / top if top else 0)
        d.add(String(left - 6, y + 3, _fit(str(lab), 36), fontName="Helvetica", fontSize=6.8, fillColor=INK, textAnchor="end"))
        d.add(Rect(left, y, max(w, 1.5), row - 4, fillColor=P.BAR_SEQUENCE[i % len(P.BAR_SEQUENCE)], strokeColor=None))
        d.add(String(left + max(w, 1.5) + 4, y + 3, f"{v:g}", fontName="Helvetica-Bold", fontSize=6.8, fillColor=INK))
    return d
