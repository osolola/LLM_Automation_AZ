"""Snapping rules, on synthetic objects (no NDA data needed)."""

from src.extract.snap import snap_branches, snap_commands
from src.schemas import Action, Command, FailLogicBranch, Provenance, Step

P = Provenance(block_path="COMMAND_00001")
BANNER = "(*\n" + "=" * 85 + "\nEnd of Code\n" + "=" * 85 + "\n*)"


def cmd(expr, confirm=None):
    a = Action(id="A0010", description="d", qualifier="P", expression=expr, confirm_expression=confirm, delay_expression=None, provenance=P)
    return Command(name="CIP", block="COMMAND_00001", enum_value=1, enabled_default=True, provenance=P, transitions=[],
                   steps=[Step(name="S0000", description="s", is_initial=True, actions=[a], provenance=P)])


SRC = cmd("'^/MSG1.CV' := \"Hi\";\n" + BANNER, "'^/X.CV' = TRUE")


def act(c):
    return c[0].steps[0].actions[0]


def test_shortened_banner_and_backwards_comment_closer_are_snapped():
    for bad in ("'^/MSG1.CV' := \"Hi\";\n(*\n=====\nEnd of Code\n=====\n*)", "'^/MSG1.CV' := \"Hi\";\n(*\n=====\nEnd of Code\n)*"):
        out, snaps = snap_commands([cmd(bad, "'^/X.CV' = TRUE")], [SRC])
        assert act(out).expression == act([SRC]).expression
        assert [s.path for s in snaps] == ["commands[0].steps[0].actions[0].expression"] and snaps[0].ratio == 1.0


def test_one_character_change_in_long_code_is_snapped_but_a_changed_value_in_short_code_is_not():
    long_src = cmd("\n".join(f"'^/MONITOR/HM_{i:02d}.CV' := FALSE;" for i in range(1, 17)))
    long_bad = cmd("\n".join(f"'^/MONITOR/HM_{i:02d}.CV' := FALSE;" for i in range(1, 17)).replace("HM_09", "HM_O9"))
    out, snaps = snap_commands([long_bad], [long_src])
    assert act(out).expression == act([long_src]).expression and len(snaps) == 1
    short_src, short_bad = cmd("'^/MONITOR/HM_01.CV' := TRUE;"), cmd("'^/MONITOR/HM_01.CV' := FALSE;")
    out, snaps = snap_commands([short_bad], [short_src])
    assert act(out).expression == "'^/MONITOR/HM_01.CV' := FALSE;" and snaps == []      # left for verification to fail


def test_omissions_and_different_values_are_never_snapped():
    out, snaps = snap_commands([cmd(SRC.steps[0].actions[0].expression, None)], [SRC])
    assert act(out).confirm_expression is None and snaps == []
    out, snaps = snap_commands([cmd("'^/OTHER.CV' := 5;", "'^/X.CV' = TRUE")], [SRC])
    assert act(out).expression == "'^/OTHER.CV' := 5;" and snaps == []


def test_commands_not_in_the_source_are_left_alone():
    other = cmd("x").model_copy(update={"block": "COMMAND_00099"})
    out, snaps = snap_commands([other], [SRC])
    assert out == [other] and snaps == []


def branch(cond, val, text):
    return FailLogicBranch(order=1, condition=cond, fail_value=val, failure_text=text, reached_via=[], provenance=P)


def test_fail_branch_snapping_collapses_whitespace_and_keeps_wrong_extent_values_wrong():
    src = branch("(('/A.CV' = 1) AND ('/B.CV' != TRUE))", "'_EM_FAILURES:Fail Monitor Fail'", "'^/SENTINEL_MONITOR/SM_FAILURE.CV'")
    near = branch("(('A.CV' = 1) AND ('/B.CV' != TRUE))", "'_EM_FAILURES:Fail Monitor Fail'", "'^/SENTINEL_MONITOR/SM_FAILURE.CV'")
    out, snaps = snap_branches([near], [src])
    assert out[0].condition == src.condition and len(snaps) == 1
    whole_assignment = branch(src.condition, src.fail_value, "'^/FAILURE.CV' := '^/SENTINEL_MONITOR/SM_FAILURE.CV'")
    out, snaps = snap_branches([whole_assignment], [src])
    assert out[0].failure_text.startswith("'^/FAILURE.CV' :=") and snaps == []
    empty = branch(src.condition, src.fail_value, "")
    assert snap_branches([empty], [src])[0][0].failure_text == "" 


def test_command_names_come_from_the_enumeration_not_the_model():
    from src.extract.snap import enforce_command_names

    enum = {0: "HOLD", 1: "CLOSED", 2: "CIP", 255: "Undefined"}
    bad = cmd("x").model_copy(update={"name": "Run Composite for CLOSED Command", "enum_value": 1})
    ok = cmd("x").model_copy(update={"name": "CIP", "enum_value": 2})
    out, snaps = enforce_command_names([bad, ok], enum)
    assert [c.name for c in out] == ["CLOSED", "CIP"]
    assert [(s.path, s.model_value, s.source_value) for s in snaps] == [("commands[0].name", "Run Composite for CLOSED Command", "CLOSED")]
    unknown = cmd("x").model_copy(update={"name": "whatever", "enum_value": 77})
    assert enforce_command_names([unknown], enum)[0][0].name == "whatever"      # not in the table: left for verification


def test_a_double_escaped_value_is_repaired_when_undoing_the_escaping_gives_the_source():
    from src.extract.snap import Snap, _snap

    out: list[Snap] = []
    source = "'^/MSG1.CV' := \"Enable SM\";\n'^/MSG2.CV' := \"\";"
    model = source.replace('"', '\\"').replace("\n", "\\n")          # what the model wrote: literal backslashes
    assert model != source and "\\n" in model
    assert _snap("x", model, source, False, out, 0.95) == source and out and out[0].ratio == 1.0
    out.clear()
    assert _snap("x", model.replace("Enable", "Disable"), source, False, out, 0.95) != source     # a genuinely different value is left alone


def test_junk_answers_are_not_plausible_but_near_copies_and_escapes_are():
    from src.extract.phase_runner import _plausible

    src = "'^/P_ACT_IDX.CV' := 0;\n'^/P_MSG1.CV' := \"\";"
    assert not _plausible("^^", src)
    assert _plausible(src, src)
    assert _plausible("'^/P_ACT_IDX.CV' := 0;\\n'^/P_MSG1.CV' := \\\"\\\";", src)   # double escaping is repaired by snapping
    assert _plausible(None, src)
