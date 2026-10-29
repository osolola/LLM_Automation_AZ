import json

import yaml
from conftest import needs_fhx
from fakeall import router

from eval.run_bakeoff import run_bakeoff

pytestmark = needs_fhx


def test_bakeoff_separates_good_from_bad_models(chunk_dir, tmp_path):
    cfg = tmp_path / "cfg.yaml"
    models = ["good-model", "bad-model"]
    cfg.write_text(yaml.safe_dump({"runs": 2, "tasks": {t: models for t in
                                   ["A_extract_commands", "B_fail_logic", "C_command_prose", "D_review_planted"]}}))
    jp, mp = run_bakeoff(cfg, chunk_dir, router(chunk_dir), __import__("pathlib").Path("eval/answer_key.yaml"), tmp_path / "res")
    cells = json.loads(jp.read_text())["cells"]

    def m(task, model, key):
        return cells[task][model]["summary"][key]["mean"]

    assert m("A_extract_commands", "good-model", "extraction_accuracy") == 1.0 and m("A_extract_commands", "good-model", "snapped_fields") == 0
    assert m("A_extract_commands", "bad-model", "extraction_accuracy_raw") < m("A_extract_commands", "bad-model", "extraction_accuracy")  # snapping helps ...
    assert m("A_extract_commands", "bad-model", "extraction_accuracy") < 1.0                                                         # ... but not omissions
    assert m("A_extract_commands", "bad-model", "snapped_fields") > 0
    assert m("B_fail_logic", "good-model", "fail_order_score") == 1.0 and m("B_fail_logic", "bad-model", "fail_order_score") == 0.0
    assert m("B_fail_logic", "good-model", "first_match_stated") == 1.0 and m("B_fail_logic", "bad-model", "first_match_stated") == 0.0
    assert m("C_command_prose", "good-model", "hallucination_count") == 0
    assert m("C_command_prose", "bad-model", "hallucination_count") > 0
    assert m("D_review_planted", "good-model", "planted_error_recall") == 1.0
    assert m("D_review_planted", "bad-model", "planted_error_recall") == 0.0
    assert cells["A_extract_commands"]["good-model"]["runs"][0]["calls"] >= 3
    md = mp.read_text()
    assert "## B_fail_logic" in md and "good-model" in md and "fail_order_score" in md
