import json

import pytest
from pydantic import ValidationError

from src.schemas import Command, EquipmentModule, ReviewFlag, Sentence, SpecDraft


def P(path):
    return {"block_path": path, "chunk_file": "FUNCTION_BLOCK__COMMAND_00002.fhx", "start_line": None, "end_line": None}


CIP = {
    "name": "CIP", "block": "COMMAND_00002", "enum_value": 2, "enabled_default": True,
    "steps": [
        {"name": "S0010", "description": "CIP State", "is_initial": False, "provenance": P("COMMAND_00002/S0010"),
         "actions": [{
             "id": "A0020", "description": "Set CIP Drain Valve to Closed", "qualifier": "P",
             "expression": "'^/CIP_DRN_VLV/REQ_SP.CV' := '^/CIP_DRN_VLV/CLOSE.CV';",
             "confirm_expression": "'^/CIP_DRN_VLV/PV_D.CV' = '^/CIP_DRN_VLV/CLOSE.CV' OR '^/CIP_DRN_VLV/_IGNORE.CV' = TRUE", "delay_expression": None,
             "provenance": P("COMMAND_00002/S0010/A0020")}]},
    ],
    "transitions": [{"name": "END", "description": "Command Complete", "expression": "( 'S0010/PENDING_CONFIRMS.CV' = 0 )",
                     "provenance": P("COMMAND_00002/END")}],
    "provenance": P("COMMAND_00002"),
}


def test_cip_command_validates_strictly_without_coercion():
    cmd = Command.model_validate(CIP, strict=True)
    assert cmd.steps[0].actions[0].expression == "'^/CIP_DRN_VLV/REQ_SP.CV' := '^/CIP_DRN_VLV/CLOSE.CV';"


def test_extra_fields_forbidden_and_frozen():
    with pytest.raises(ValidationError):
        Command.model_validate({**CIP, "surprise": 1})
    cmd = Command.model_validate(CIP)
    with pytest.raises(ValidationError):
        cmd.name = "HOLD"


def test_sentence_requires_provenance():
    with pytest.raises(ValidationError):
        Sentence(text="The valve closes.", provenance=[])
    assert Sentence(text="The valve closes.", provenance=[{"block_path": "COMMAND_00001"}]).provenance[0].block_path


@pytest.mark.parametrize("word", ["bug", "error", "incorrect", "wrong", "misconfigured", "Wrong"])
def test_flag_summary_cannot_assert_a_defect(word):
    base = dict(id="F1", severity="question", summary="x", detail="d", provenance=[{"block_path": "COMMAND_00002"}], question="Confirm?")
    ReviewFlag(**base)
    with pytest.raises(ValidationError):
        ReviewFlag(**{**base, "summary": f"CIP is {word}"})


def test_draft_status_is_always_draft():
    d = SpecDraft(module_name="m", generated_at="2026-01-01T00:00:00Z", model_versions={}, sections=[], flags=[])
    assert "DRAFT" in d.status


def test_json_schemas_export():
    for model in (EquipmentModule, SpecDraft):
        s = model.model_json_schema()
        json.dumps(s)
        assert s["additionalProperties"] is False


def test_split_sentences_accepts_tag_before_or_after_the_full_stop_and_splits_runs():
    from src.verify.prose import split_sentences

    got, rest = split_sentences("It has 16 slots [MONITOR]. The total is 32 [MONITOR/HM_01][MONITOR/SM_01]. Done. [HEADER]")
    assert rest == ""
    assert [(t, p) for t, p in got] == [
        ("It has 16 slots.", ["MONITOR"]), ("The total is 32.", ["MONITOR/HM_01", "MONITOR/SM_01"]), ("Done.", ["HEADER"])]
    got, rest = split_sentences("A tagged sentence. [HEADER] And an untagged one")
    assert got == [("A tagged sentence.", ["HEADER"])] and rest == "And an untagged one"
