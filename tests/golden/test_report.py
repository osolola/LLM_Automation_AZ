import pytest
from conftest import FHX, needs_fhx
from pypdf import PdfReader

from eval.reference_draft import reference_draft
from src.ingest.detect import detect_main_class
from src.ingest.store import ChunkStore
from src.report.classparams import class_parameter_rows, embedded_parameter_instance_count
from src.report.pdf import build_pdf
from src.report.trends import compute_trends
from src.review.deterministic import module_flags
from src.verify.oracle import build_oracle

pytestmark = needs_fhx


@pytest.fixture(scope="module")
def module(chunk_dir):
    return build_oracle(chunk_dir)


@pytest.fixture(scope="module")
def rows(chunk_dir):
    return class_parameter_rows(ChunkStore(chunk_dir))


def squash(s):
    return "".join(s.split())


def pdf_text(path):
    return "\n".join(p.extract_text() for p in PdfReader(str(path)).pages)


def test_class_parameter_table_matches_what_fhx2dds_shows(rows, chunk_dir):
    assert len(rows) == 282 and embedded_parameter_instance_count(ChunkStore(chunk_dir)) == 115
    by = {r.name: r for r in rows}
    first = rows[0]
    assert (first.name, first.type, first.category, first.connection, first.value, first.notes) == (
        "VERSION_CLASS", "32 bit unsigned integer", "Operating", "Internal", "2", "Read-only, Not editable")
    a_pv = by["A_PV"]
    assert (a_pv.type, a_pv.value, a_pv.notes) == ("Named Set", "Undefined (EM_CIPDRN)", "History CV: 60 s / 240 min\nRead-only, Not editable, Not configurable")
    assert by["A_COMMAND"].notes == "History CV: 60 s / 240 min\nNot editable"
    assert (by["DEV1_ID"].connection, by["DEV1_ID"].value, by["MY_TAG"].value) == ("Input", "Not Used", "EM Name")
    assert (by["ACQ_MASK"].connection, by["OWNER_ID"].value, by["A_STATE"].value) == ("Internal read only", "(None)", "Idle ($phase_state)")
    m = by["MODULE_ALM"]
    assert (m.type, m.category, m.notes) == ("Alarm", "Alarm", "Exposed")
    assert m.value == "Alarm type: Module Error\nPriority: CRITICAL-PROCESS\nEnabled: T\nAlarm parameter: BAD_ACTIVE\nPARAM1: MERROR\nPARAM2: MSTATUS"
    assert by["HORN_ALM"].value == "Alarm type: OAR Horn\nPriority: ADVISORY\nEnabled: T\nAlarm parameter: HORN" and by["HORN_ALM"].notes == ""
    assert (by["A_ABT_ON_NEW_CMD"].value, by["TRANS"].value, by["PCSD_VERSION"].value) == ("True", "255", "12.0.0")


def test_pdf_is_laid_out_like_fhx2dds_then_our_sections_then_trends(module, rows, chunk_dir, tmp_path):
    draft = reference_draft(module).model_copy(update={"flags": module_flags(module)})
    out = build_pdf(draft, module, tmp_path / "r.pdf", source_name="_EM-CIPDRN-CL.fhx", snaps=4, class_rows=rows,
                    non_class_instances=embedded_parameter_instance_count(ChunkStore(chunk_dir)))
    pages = [p.extract_text() for p in PdfReader(str(out)).pages]
    text = "\n".join(pages)
    flat = squash(text)
    assert "TableofContents" in squash(pages[0]) and "VF-306953-DDS-A2RevA" in squash(pages[0])
    assert f"Page1of{len(pages)}" in squash(pages[0]) and "Generated" in pages[0] and "bydds-pipelinefrom_EM-CIPDRN-CL.fhx" in squash(pages[0])
    order = ["6.1.1DeviceAssignments", "6.1.2GeneralProperties", "6.1.3InstanceConfigurableParameters", "6.1.4ClassParameters",
             "6.1.5CommandDescriptions", "6.1.6FailureandAlarmBehavior", "6.1.7OperationOverview", "AppendixA.", "7.Summary:TrendsintheData"]
    body = flat[flat.index("6.EquipmentModules", flat.index("TableofContents") + 800):]
    pos = [body.index(h) for h in order]
    assert pos == sorted(pos)
    for needle in ["The115parameterinstances", "(282parameters)", "VERSION_CLASS", "Undefined(EM_CIPDRN)", "DEV16_ID", "CIP_DRN_VLV", "PCSD_EM1_120_DT",
                   "'^/CIP_DRN_VLV/REQ_SP.CV':='^/CIP_DRN_VLV/CLOSE.CV';", "_EM_FAILURES:DeviceFailure", "DUP-CLOSED-CIP", "216of282", "4value(s)"]:
        assert needle in flat, needle
    assert pages[-1].strip().endswith(f"Page {len(pages)} of {len(pages)}") or f"Page{len(pages)}of{len(pages)}" in squash(pages[-1])


def test_explanations_are_bullets_not_paragraphs(module, rows, tmp_path):
    draft = reference_draft(module)
    out = build_pdf(draft, module, tmp_path / "b.pdf", class_rows=rows)
    text = pdf_text(out)
    n_sentences = sum(len(s.sentences) for s in draft.sections)
    assert text.count("\u2022") + text.count("\x7f") >= n_sentences   # one bullet per sentence (the PDF text extractor reports the glyph as \x7f)
    assert squash(draft.sections[0].sentences[0].text) in squash(text)


def test_instance_sections_say_plainly_that_instance_data_is_not_in_the_export(module, rows, tmp_path):
    out = build_pdf(reference_draft(module), module, tmp_path / "i.pdf", class_rows=rows)
    assert "instances file, which is not part of the FHX export" in " ".join(pdf_text(out).split())


def test_trends_are_computed_from_the_data_and_every_number_is_checkable(module, rows):
    t = compute_trends(rows, module)
    text = " ".join(f for x in t for f in x.findings)
    assert "282 parameters" in text and "216 of 282" in text and "76 parameters" in text
    assert "3 commands contain 23 actions" in text and "CLOSED and CIP share 4 identical" in text
    assert "2 of 32 monitor slots" in text and "6 checks are evaluated in order" in text and "nested 6 levels" in text
    assert "5 alarms, 5 enabled and 3 exposed" in text
    type_rows = next(x.rows for x in t if x.headers[:1] == ["Type"])
    assert sum(r[1] for r in type_rows) == 282                          # the distribution adds up to the whole table
    fam = next(x.rows for x in t if x.headers[:1] == ["Family"])
    assert sum(r[1] for r in fam) == 216


def test_pdf_without_a_module_still_builds_for_mock_mode(module, tmp_path):
    out = build_pdf(reference_draft(module), None, tmp_path / "m.pdf")
    t = pdf_text(out)
    assert "Class Parameters" not in t and "Summary: Trends" not in t and "Table of Contents" in t


def test_main_class_is_detected_from_the_real_export():
    name, candidates = detect_main_class(FHX)
    assert name == "_EM-CIPDRN-CL" and candidates == ["_EM-CIPDRN-CL"]   # _V12_120_M is embedded, so it is excluded


def test_a_long_source_tag_list_is_shortened_in_the_pdf(module, rows, tmp_path):
    from src.schemas import Provenance, Section, Sentence
    d = reference_draft(module)
    many = Sentence(text="All six checks run in order.", provenance=[Provenance(block_path=f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}") for i in range(1, 7)])
    d = d.model_copy(update={"sections": [Section(heading="Failure and Alarm Behavior", number="6.1.6", sentences=[many])]})
    text = squash(pdf_text(build_pdf(d, None, tmp_path / "t.pdf")))
    assert "BRANCH_1,MODULE_CLASS/FAIL_EXPRESSION/BRANCH_2,+4more" in text and "BRANCH_6" not in text


def test_the_pdf_is_byte_identical_every_time_for_the_same_data(module, rows, chunk_dir, tmp_path, monkeypatch):
    from src.generate.template import template_draft
    monkeypatch.setenv("DDS_FIXED_DATE", "01-Jan-2027")
    monkeypatch.setenv("DDS_FIXED_DATE", "01-Jan-2027")
    store = ChunkStore(chunk_dir)
    kw = dict(source_name="_EM-CIPDRN-CL.fhx", class_rows=rows, non_class_instances=embedded_parameter_instance_count(store))
    flags = module_flags(module)
    a = build_pdf(template_draft(module).model_copy(update={"flags": flags}), module, tmp_path / "a.pdf", **kw).read_bytes()
    b = build_pdf(template_draft(module).model_copy(update={"flags": flags}), module, tmp_path / "b.pdf", **kw).read_bytes()
    assert a == b and len(a) > 20_000
    assert b"01-Jan-2027" in b"".join(p.extract_text().encode() for p in PdfReader(str(tmp_path / "a.pdf")).pages)
