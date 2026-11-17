"""One fixed colour scheme for the whole report (tables, diagrams, charts, legend). Light tints that still print."""

from __future__ import annotations

from reportlab.lib import colors

RED = colors.HexColor("#f2b8b5")
ORANGE = colors.HexColor("#f8d3a8")
YELLOW = colors.HexColor("#fbf0a8")
BLUE = colors.HexColor("#bfd9f2")
GREEN = colors.HexColor("#d4ecd0")
PURPLE = colors.HexColor("#e1d7f1")
GREY = colors.HexColor("#e6e6e6")
AMBER = colors.HexColor("#fcebc4")
TEAL = colors.HexColor("#c9ebe6")

# strong versions for lines, arrows and chart bars
RED_D, ORANGE_D, YELLOW_D = colors.HexColor("#c0392b"), colors.HexColor("#d9822b"), colors.HexColor("#c9a800")
BLUE_D, GREEN_D, PURPLE_D = colors.HexColor("#2b6cb0"), colors.HexColor("#2f855a"), colors.HexColor("#6b46c1")
GREY_D, TEAL_D = colors.HexColor("#6b6b6b"), colors.HexColor("#1f8a7d")

PRIORITY = {"CRITICAL-PROCESS": RED, "PRIORITY": ORANGE, "ADVISORY": YELLOW, "PROMPT": BLUE, "LOG": GREY}
PRIORITY_D = {"CRITICAL-PROCESS": RED_D, "PRIORITY": ORANGE_D, "ADVISORY": YELLOW_D, "PROMPT": BLUE_D, "LOG": GREY_D}
_FAIL_SEQUENCE = [RED, ORANGE, YELLOW, PURPLE, TEAL, BLUE]
_FAIL_SEQUENCE_D = [RED_D, ORANGE_D, YELLOW_D, PURPLE_D, TEAL_D, BLUE_D]
BAR_SEQUENCE = [BLUE_D, GREEN_D, ORANGE_D, PURPLE_D, TEAL_D, RED_D, YELLOW_D, GREY_D]


def fail_colors(labels: list[str], strong: bool = False) -> dict[str, colors.Color]:
    """Each distinct failure value gets a fixed colour by order of first appearance; 'OK' is always green."""
    seq = _FAIL_SEQUENCE_D if strong else _FAIL_SEQUENCE
    ok = GREEN_D if strong else GREEN
    out: dict[str, colors.Color] = {}
    for label in labels:
        if label not in out:
            out[label] = ok if label == "OK" else seq[len([k for k, v in out.items() if k != "OK"]) % len(seq)]
    return out


def priority_of(value: str) -> str:
    """Priority name from an alarm's class-value text ('Priority: ADVISORY ...')."""
    for line in value.splitlines():
        if line.startswith("Priority: "):
            return line[len("Priority: "):].strip()
    return ""


LEGEND = [
    (RED, "Alarm priority CRITICAL-PROCESS, or a failure value"),
    (ORANGE, "Alarm priority PRIORITY"),
    (YELLOW, "Alarm priority ADVISORY"),
    (BLUE, "Alarm priority PROMPT; history collection; raised by code (review)"),
    (GREY, "Alarm priority LOG; 'Not Used' placeholder; action that only sets operator messages"),
    (GREEN, "Action that changes state; monitor in use; failure value OK"),
    (AMBER, "Protected parameter (read-only, not editable or not configurable)"),
    (PURPLE, "Raised by a model (review)"),
]
