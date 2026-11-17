"""Extraction plumbing and the verification suite, against the real chunks (CLAUDE.md section 4).

The model is scripted (see tests/fakellm.py), so these tests check the pipeline and the verifiers, not a model.
"""

import json

import pytest
from conftest import needs_fhx
from fakellm import SETTINGS, FakeModel

from src.extract.runner import extract_module
from src.ingest.store import ChunkStore
from src.schemas import EquipmentModule
from src.verify.compare import compare_to_oracle
from src.verify.coverage import load_key, verify_coverage
from src.verify.oracle import build_oracle
from src.verify.provenance import verify_provenance
from src.verify.verbatim import verify_extraction

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def store(chunk_dir):
    return ChunkStore(chunk_dir)


@pytest.fixture(scope="module")
def extracted(chunk_dir, store, tmp_path_factory):
    fm = FakeModel(chunk_dir, fail_first={"alarms"})
    res = extract_module(store, fm.client(tmp_path_factory.mktemp("calls")), SETTINGS)
    return res, fm


def full_report(module, store, chunk_dir):
    r = verify_extraction(module, store).merge(verify_provenance(module, store)).merge(verify_coverage(module, load_key()))
    return r.merge(compare_to_oracle(module, build_oracle(chunk_dir)))


def test_pipeline_runs_and_retries_bad_json(extracted):
    res, fm = extracted
    assert res.ok and res.module is not None
    stats = {s.section: s for s in res.stats}
    assert stats["alarms"].attempts == 2          # first answer was prose, retry succeeded
    branch_stats = [s for k, s in stats.items() if k.startswith("fail_logic:")]
    assert len(branch_stats) == 6 and all(s.model == SETTINGS.model_logic for s in branch_stats)   # one call per branch
    assert all(s.model == SETTINGS.model_extract for k, s in stats.items() if not k.startswith("fail_logic:"))
    assert sorted(k for k in stats if k.startswith("transitions:")) == ["transitions:COMMAND_00000", "transitions:COMMAND_00001", "transitions:COMMAND_00002"]
    assert sum(k.startswith("actions:") for k in stats) == 7 and "embedded" in stats    # one call per batch of actions, one for all embedded modules


def test_extracted_module_passes_all_verification(extracted, store, chunk_dir):
    res, _ = extracted
    rep = full_report(res.module, store, chunk_dir)
    assert rep.passed, [(f.kind, f.field_path, f.found[:40]) for f in rep.failures[:5]]
    assert rep.checks_run > 500


def test_facts_from_claude_md_section_4(extracted):
    m = extracted[0].module
    assert [(c.name, c.enum_value) for c in m.commands] == [("HOLD", 0), ("CLOSED", 1), ("CIP", 2)]
    cip = next(c for c in m.commands if c.name == "CIP")
    a = next(a for s in cip.steps if s.name == "S0010" for a in s.actions if a.id == "A0020")
    assert a.expression == "'^/CIP_DRN_VLV/REQ_SP.CV' := '^/CIP_DRN_VLV/CLOSE.CV';"
    assert {x.parameter: x.priority for x in m.alarms} == {
        "MODULE_ALM": "CRITICAL-PROCESS", "FAIL_ALM": "PRIORITY", "HORN_ALM": "ADVISORY", "PROMPT_ALM": "PROMPT", "BYPASS_ON": "LOG"}
    assert len(m.monitors) == 32 and sorted(x.slot for x in m.monitors if x.configured) == ["HM_01", "SM_01"]
    assert [b.order for b in m.fail_logic] == [1, 2, 3, 4, 5, 6]
    assert "SM_HEALTHY = FALSE" in m.fail_logic[0].condition


def test_provenance_lines_are_filled_in_by_code(extracted, store):
    a = extracted[0].module.commands[2].steps[1].actions[1]
    assert a.provenance.chunk_file == "FUNCTION_BLOCK__COMMAND_00002.fhx"
    assert a.provenance.start_line and a.provenance.end_line


def _mutate(extracted, fn):
    d = json.loads(extracted[0].module.model_dump_json())
    fn(d)
    return EquipmentModule.model_validate(d)


def test_planted_error_one_character_in_an_expression_is_caught_at_the_exact_field(extracted, store, chunk_dir):
    def plant(d):
        a = d["commands"][2]["steps"][1]["actions"][1]
        a["expression"] = a["expression"].replace("CIP_DRN_VLV/CLOSE", "CIP_DRN_VLX/CLOSE")

    rep = full_report(_mutate(extracted, plant), store, chunk_dir)
    assert not rep.passed
    paths = {f.field_path for f in rep.failures if f.kind == "verbatim"}
    assert "commands[2].steps[1].actions[1].expression" in paths


def test_planted_error_quote_change_is_caught(extracted, store, chunk_dir):
    def plant(d):
        d["fail_logic"][2]["failure_text"] = d["fail_logic"][2]["failure_text"].replace('"', "'")

    rep = full_report(_mutate(extracted, plant), store, chunk_dir)
    assert any(f.field_path == "fail_logic[2].failure_text" for f in rep.failures)


def test_planted_error_swapped_fail_branches_caught(extracted, store, chunk_dir):
    def plant(d):
        fl = d["fail_logic"]
        fl[0], fl[1] = fl[1], fl[0]
        fl[0]["order"], fl[1]["order"] = 1, 2

    rep = full_report(_mutate(extracted, plant), store, chunk_dir)
    assert any(f.kind in ("coverage", "oracle") and "fail_logic" in f.field_path for f in rep.failures)


def test_planted_error_wrong_configured_monitor_caught(extracted, store, chunk_dir):
    def plant(d):
        for m in d["monitors"]:
            if m["slot"] == "HM_02":
                m["configured"] = True

    rep = full_report(_mutate(extracted, plant), store, chunk_dir)
    assert any(f.field_path == "count.configured_monitors" for f in rep.failures)


def test_planted_error_missing_alarm_caught(extracted, store, chunk_dir):
    rep = full_report(_mutate(extracted, lambda d: d["alarms"].pop()), store, chunk_dir)
    assert any(f.field_path == "count.alarms" for f in rep.failures)


def test_planted_error_bad_provenance_caught(extracted, store, chunk_dir):
    def plant(d):
        d["alarms"][0]["provenance"]["block_path"] = "NOT_A_CHUNK/X"

    rep = full_report(_mutate(extracted, plant), store, chunk_dir)
    assert any(f.kind == "provenance" and f.field_path == "alarms[0]" for f in rep.failures)


def test_a_model_that_never_returns_json_fails_the_section(chunk_dir, store, tmp_path):
    fm = FakeModel(chunk_dir)
    fm.fail_first = set()
    orig = fm.answer
    fm.answer = lambda p: "prose" if "every alarm below" in p else orig(p)
    res = extract_module(store, fm.client(tmp_path), SETTINGS)
    assert res.module is None and not res.ok
    bad = [s for s in res.stats if not s.ok]
    assert [s.section for s in bad] == ["alarms"] and bad[0].attempts == 3


def test_near_copies_are_snapped_to_the_source_and_logged(chunk_dir, store, tmp_path):
    def one_char(payload):
        a = payload["actions"][1]
        a["expression"] = a["expression"].replace("CIP_DRN_VLV/CLOSE", "CIP_DRN_VLX/CLOSE")      # one character
        return payload

    def banner(payload):
        payload["actions"][0]["expression"] = payload["actions"][0]["expression"].replace("=====", "==")
        return payload

    fm = FakeModel(chunk_dir, tamper={"actions:COMMAND_00002/S0010#0": one_char, "actions:COMMAND_00002/S0000#0": banner})
    res = extract_module(store, fm.client(tmp_path), SETTINGS)
    paths = {sn.path for sn in res.snaps}
    assert "commands[2].steps[1].actions[1].expression" in paths
    assert all(sn.ratio >= 0.9 and sn.model_value != sn.source_value for sn in res.snaps)
    rep = full_report(res.module, store, chunk_dir)
    assert rep.passed, [(f.field_path) for f in rep.failures[:5]]          # the document gets the exact source text
    a = res.module.commands[2].steps[1].actions[1]
    assert a.expression == "'^/CIP_DRN_VLV/REQ_SP.CV' := '^/CIP_DRN_VLV/CLOSE.CV';"


def test_missing_or_different_values_are_not_snapped_and_still_fail_verification(chunk_dir, store, tmp_path):
    def damage(payload):
        payload["actions"][1]["confirm_expression"] = None            # omission
        payload["actions"][1]["expression"] = "'^/OTHER/THING.CV' := 5;"   # a different value
        return payload

    res = extract_module(store, FakeModel(chunk_dir, tamper={"actions:COMMAND_00002/S0010#0": damage}).client(tmp_path), SETTINGS)
    assert not any(sn.path.startswith("commands[2].steps[1].actions[1]") for sn in res.snaps)
    rep = full_report(res.module, store, chunk_dir)
    assert not rep.passed
    assert any(f.field_path == "commands[2].steps[1].actions[1].expression" for f in rep.failures)


def test_the_model_may_write_comments_as_empty_placeholders_and_code_restores_the_source(chunk_dir, store, tmp_path):
    """Speed: the model skips comment banners ('(**)'); the exact source comments come back from the source."""
    import re

    def strip_comments(payload):
        for a in payload["actions"]:
            a["expression"] = re.sub(r"\(\*.*?\*\)", "(**)", a["expression"], flags=re.DOTALL)
        return payload

    tamper = {f"actions:COMMAND_0000{i}/S00{j}0#0": strip_comments for i in range(3) for j in range(3)}
    res = extract_module(store, FakeModel(chunk_dir, tamper=tamper).client(tmp_path), SETTINGS)
    assert res.ok and any(sn.path.endswith(".expression") and "(**)" in sn.model_value for sn in res.snaps)
    rep = full_report(res.module, store, chunk_dir)
    assert rep.passed, [f.field_path for f in rep.failures[:5]]
    hold_a = res.module.commands[0].steps[0].actions[0].expression
    assert "End of Code" in hold_a or "Clear OAR" in hold_a and "(**)" not in hold_a
