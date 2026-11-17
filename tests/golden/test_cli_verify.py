import json
import shutil

from conftest import needs_fhx
from typer.testing import CliRunner

from src.cli import app
from src.verify.oracle import build_oracle

pytestmark = needs_fhx
MOD = "_EM-CIPDRN-CL"


def setup_data(tmp_path, chunk_dir):
    shutil.copytree(chunk_dir, tmp_path / "chunks" / MOD)
    (tmp_path / "extracted").mkdir()
    m = build_oracle(chunk_dir)
    p = tmp_path / "extracted" / f"{MOD}.json"
    p.write_text(m.model_dump_json(indent=2))
    return p


def test_dds_verify_exits_zero_on_clean_module(tmp_path, chunk_dir):
    setup_data(tmp_path, chunk_dir)
    res = CliRunner().invoke(app, ["verify", "--module", MOD, "--data", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert json.loads((tmp_path / "extracted" / f"{MOD}.verify.json").read_text())["passed"] is True


def test_dds_verify_exits_nonzero_and_names_the_planted_field(tmp_path, chunk_dir):
    p = setup_data(tmp_path, chunk_dir)
    d = json.loads(p.read_text())
    d["alarms"][2]["priority"] = "CRITICAL-PROCESX"
    p.write_text(json.dumps(d))
    res = CliRunner().invoke(app, ["verify", "--module", MOD, "--data", str(tmp_path)])
    assert res.exit_code == 1
    assert "alarms[2].priority" in res.output
