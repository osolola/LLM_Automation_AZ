"""Golden tests for the chunker against CLAUDE.md section 4 (needs the real, gitignored FHX)."""

import json
import re

from conftest import FHX, needs_fhx

from src.ingest.splitter import string_literals
from src.ingest.strip import strip_noise

pytestmark = needs_fhx

CHILDREN = {"COMMAND_00000", "COMMAND_00001", "COMMAND_00002", "MONITOR", "CIP_DRN_VLV", "ACT1", "BFO1", "BFI1"}


def test_brace_counts_in_source():
    text = FHX.read_bytes().decode("utf-16")
    assert text.count("{") == 4828
    assert text.count("}") == 4828


def test_target_size_before_stripping(chunk_run):
    # CLAUDE.md quotes ~174,600 chars for the CRLF file; ours is LF, so add one char per line.
    t = chunk_run.chunkset.target
    crlf_chars = len(t.raw) + (t.end_line - t.start_line)
    assert 174_000 < crlf_chars < 175_500
    assert chunk_run.target_chars_after < chunk_run.target_chars_before


def test_target_counts(chunk_run):
    raw = chunk_run.chunkset.target.raw
    assert len(re.findall(r"^  ATTRIBUTE NAME=", raw, re.MULTILINE)) == 282
    assert len(re.findall(r"^  ATTRIBUTE_INSTANCE NAME=", raw, re.MULTILINE)) == 397


def test_index_has_library_blocks(chunk_run):
    names = {e["name"] for e in chunk_run.index}
    for n in ["_V12_120_M", "C_SNTL_16MON120", "C_H_16MON120", "C_DC_CTRL120", "C_DC_ML120", "C_CNL_WT_EM120",
              "C_OAR_ENG_EM120", "EM_CIPDRN", "PCSD_POLICY"]:
        assert n in names, n


def test_exactly_eight_child_blocks(chunk_run):
    kids = {s.id for s in chunk_run.subchunks if s.keyword in ("FUNCTION_BLOCK", "MODULE_BLOCK")}
    assert kids == CHILDREN


def test_command_chunk_has_resolved_sfc(chunk_dir):
    cip = (chunk_dir / "FUNCTION_BLOCK__COMMAND_00002.fhx").read_text(encoding="utf-8")
    assert "'^/CIP_DRN_VLV/REQ_SP.CV' := '^/CIP_DRN_VLV/CLOSE.CV';" in cip
    assert 'STEP NAME="S0010"' in cip


def test_stripping_changes_nothing_inside_strings(chunk_run):
    for blk in chunk_run.chunkset.all_blocks():
        stripped, _, _ = strip_noise(blk.raw)
        assert string_literals(stripped) == string_literals(blk.raw), blk.name


def test_fail_expression_byte_identical_after_stripping(chunk_run):
    mon = next(s for s in chunk_run.subchunks if s.id == "MONITOR")
    stripped, removed, _ = strip_noise(mon.text)
    assert removed > 0

    def fail_expr(t):
        i = t.index('ATTRIBUTE_INSTANCE NAME="FAIL_EXPRESSION/T_EXPRESSION"')
        return string_literals(t[i : i + 40000])[1]  # [0] is the NAME

    assert fail_expr(stripped) == fail_expr(mon.text)


def test_index_json_shape(chunk_dir):
    idx = json.loads((chunk_dir / "index.json").read_text())
    for e in idx["chunks"]:
        assert {"name", "keyword", "char_count", "est_tokens", "file", "start_line", "end_line"} <= e.keys()
        assert (chunk_dir / e["file"]).exists()
    assert (chunk_dir / "MODULE_CLASS___EM-CIPDRN-CL.fhx").exists()
