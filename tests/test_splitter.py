"""Synthetic splitter/strip tests: no NDA data needed."""

import pytest

from src.ingest.splitter import ChunkerError, line_start_in_string, split_top_level, string_literals
from src.ingest.strip import strip_noise

SAMPLE = '''SCHEMA
 user="X" time=1/* "c" */
{
  VERSION=1
}
MODULE_CLASS NAME="M" CATEGORY="A/B"
{
  DESCRIPTION="has } brace and { brace"
  RECTANGLE= { X=1 Y=2 H=3 W=4 }
  FUNCTION_BLOCK NAME="F" DEFINITION="D"
  {
    ID=123
    EXPRESSION="a := ""x}"";
ID=999
RECTANGLE= { X=1 Y=2 H=3 W=4 }
(* } *)
b := 1;"
  }
}
'''


def test_braces_in_strings_and_escaped_quotes_do_not_break_depth():
    blocks = split_top_level(SAMPLE)
    assert [b.keyword for b in blocks] == ["SCHEMA", "MODULE_CLASS"]
    cls = blocks[1]
    assert cls.name == "M" and cls.attrs["CATEGORY"] == "A/B"
    assert "FUNCTION_BLOCK NAME=\"F\"" in cls.raw
    assert cls.raw.rstrip().endswith("}")


def test_header_comment_with_quotes_is_ignored():
    assert split_top_level(SAMPLE)[0].attrs["time"] == "1"


def test_line_numbers():
    cls = split_top_level(SAMPLE)[1]
    assert cls.start_line == 6 and cls.end_line == 19


def test_unbalanced_raises_with_line_number():
    with pytest.raises(ChunkerError, match="never closed"):
        split_top_level("MODULE_CLASS NAME=\"x\"\n{\n  A=1\n")
    with pytest.raises(ChunkerError, match="line 4"):
        split_top_level("SCHEMA\n{\n}\n}\n")


def test_strip_never_touches_expression_strings():
    cls = split_top_level(SAMPLE)[1]
    before = string_literals(cls.raw)
    stripped, removed, kept = strip_noise(cls.raw)
    assert removed > 0
    assert string_literals(stripped) == before
    assert "ID=999" in stripped and "RECTANGLE= { X=1 Y=2 H=3 W=4 }\n(*" in stripped
    # whole-line noise outside strings is gone
    assert "    ID=123" not in stripped
    assert "  RECTANGLE= { X=1 Y=2 H=3 W=4 }\n  FUNCTION_BLOCK" not in stripped
    assert len(kept) == stripped.count("\n") + 1


def test_line_start_in_string():
    flags = line_start_in_string('A="x\ny\nz"\nB=1')
    assert flags == [False, True, True, False]
