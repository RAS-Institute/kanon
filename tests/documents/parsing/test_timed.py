"""Parsing in a child process: the blocks come back, and so does every way it can end badly."""

import json
from pathlib import Path

import pytest

from kanon.documents.errors import (
    ArchiveTooLargeError,
    DocumentParseError,
    EncryptedDocumentError,
    ParseMemoryLimitError,
    ParserStoppedError,
    ParseTimeoutError,
    TooManyBlocksError,
)
from kanon.documents.parsing.limits import DEFAULT_LIMITS
from kanon.documents.parsing.markdown import MarkdownParser
from kanon.documents.parsing.timed import parse_within
from tests.documents.files import DOCX_TYPE, MARKDOWN_TYPE, PDF_TYPE
from tests.documents.parsing.documents import (
    write_docx_of_repeated_xml,
    write_encrypted_pdf,
    write_pdf_of_contents,
)

POLICY = Path(__file__).parent / "policy.md"
MEBIBYTE = 1024 * 1024
# Ample for the files below, which the parsers refuse at a limit; not enough for the forms they
# expand to when read without one (1.2 GB for 2 MB of Markdown).
MEMORY_BOUND = 512 * MEBIBYTE
TIMEOUT_SECONDS = 60
# The smallest element python-docx accepts, which makes its lxml tree largest per byte.
EMPTY_PARAGRAPH = "<w:p/>"
# A table whose first row continues a merge from a row above it, which it does not have.
VERTICALLY_MERGED_FIRST_ROW = (
    "<w:tbl><w:tblGrid><w:gridCol/></w:tblGrid>"
    "<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr></w:tbl>"
)

MARKER = "SECRETPASSAGE"


def test_the_child_returns_the_same_blocks_as_the_parser() -> None:
    assert parse_within(
        MARKDOWN_TYPE, POLICY.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND
    ) == MarkdownParser().parse(POLICY.read_bytes())


def test_a_file_the_parser_refuses_comes_back_with_the_parsers_message(tmp_path: Path) -> None:
    path = write_encrypted_pdf(tmp_path / "locked.pdf", [[(760, "Secret.")]])

    with pytest.raises(DocumentParseError, match="protected with a password") as refused:
        parse_within(PDF_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    assert str(refused.value) == str(EncryptedDocumentError())


def test_a_child_that_ends_without_an_answer_is_reported_as_stopped(tmp_path: Path) -> None:
    # python-docx raises ValueError while reading this table's rows, after the parser's guarded
    # open, so the child crashes on it instead of answering.
    path = write_docx_of_repeated_xml(tmp_path / "merged.docx", VERTICALLY_MERGED_FIRST_ROW, 1)

    with pytest.raises(ParserStoppedError):
        parse_within(DOCX_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)


def test_what_pypdf_says_of_a_malformed_pdf_reaches_no_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    content = f"/Span <</ActualText ({MARKER} one) garbage zz>> BDC BT (x) Tj ET EMC"
    path = write_pdf_of_contents(tmp_path / "malformed.pdf", [content.encode()])

    with pytest.raises(DocumentParseError):
        parse_within(PDF_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    out, err = capfd.readouterr()
    assert MARKER not in out + err


def test_an_error_no_parser_expects_is_logged_without_its_message(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    # python-docx quotes a column span that is not a number in the ValueError it raises.
    table = (
        "<w:tbl><w:tblGrid><w:gridCol/></w:tblGrid><w:tr><w:tc><w:tcPr>"
        f'<w:gridSpan w:val="{MARKER}"/></w:tcPr><w:p/></w:tc></w:tr></w:tbl>'
    )
    path = write_docx_of_repeated_xml(tmp_path / "span.docx", table, 1)

    with pytest.raises(ParserStoppedError):
        parse_within(DOCX_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    out, err = capfd.readouterr()
    assert MARKER not in out + err
    lines = [json.loads(line) for line in out.splitlines()]
    (entry,) = [line for line in lines if line["logger"] == "kanon.documents.parsing.timed"]
    assert entry["error_type"] == "ValueError"
    assert "docx" in entry["raised_at"][-1]


def test_a_child_still_running_at_the_deadline_is_stopped() -> None:
    with pytest.raises(ParseTimeoutError):
        parse_within(MARKDOWN_TYPE, POLICY.read_bytes(), 0.001, MEMORY_BOUND)


def test_markdown_past_the_block_limit_is_refused_before_it_outgrows_the_memory_bound(
    tmp_path: Path,
) -> None:
    path = tmp_path / "short-paragraphs.md"
    path.write_text("a\n\n" * (DEFAULT_LIMITS.max_blocks * 3), encoding="utf-8")
    assert path.stat().st_size < MEBIBYTE

    with pytest.raises(DocumentParseError) as refused:
        parse_within(MARKDOWN_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    assert str(refused.value) == str(TooManyBlocksError(DEFAULT_LIMITS.max_blocks))


def test_a_docx_past_the_expanded_size_limit_is_refused_within_the_memory_bound(
    tmp_path: Path,
) -> None:
    count = DEFAULT_LIMITS.max_docx_expanded_bytes // len(EMPTY_PARAGRAPH) + 1
    path = write_docx_of_repeated_xml(tmp_path / "expands.docx", EMPTY_PARAGRAPH, count)
    assert path.stat().st_size < MEBIBYTE

    with pytest.raises(DocumentParseError) as refused:
        parse_within(DOCX_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    expected = ArchiveTooLargeError(DEFAULT_LIMITS.max_docx_expanded_bytes)
    assert str(refused.value) == str(expected)


def test_a_docx_whose_tree_outgrows_the_memory_limit_fails_with_a_memory_reason(
    tmp_path: Path,
) -> None:
    # 48 MiB of XML, within the expanded-size limit, is a tree of about 1 GiB.
    count = 48 * MEBIBYTE // len(EMPTY_PARAGRAPH)
    path = write_docx_of_repeated_xml(tmp_path / "large-tree.docx", EMPTY_PARAGRAPH, count)

    with pytest.raises(DocumentParseError) as refused:
        parse_within(DOCX_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    assert str(refused.value) == str(ParseMemoryLimitError(MEMORY_BOUND))


def test_a_markdown_table_that_outgrows_the_memory_limit_fails_with_a_memory_reason(
    tmp_path: Path,
) -> None:
    # One table: markdown-it makes all its rows in one step, which only the memory limit stops.
    path = tmp_path / "long-table.md"
    path.write_text("| a |\n| - |\n" + "a\n" * 500_000, encoding="utf-8")
    assert path.stat().st_size < MEBIBYTE

    with pytest.raises(DocumentParseError) as refused:
        parse_within(MARKDOWN_TYPE, path.read_bytes(), TIMEOUT_SECONDS, MEMORY_BOUND)

    assert str(refused.value) == str(ParseMemoryLimitError(MEMORY_BOUND))
