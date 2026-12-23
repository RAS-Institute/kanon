"""The DOCX parser: Word heading styles set the path; lists, tables and the zip-bomb guard."""

import tracemalloc
from pathlib import Path
from typing import Final

import docx
import pytest

from kanon.documents.errors import (
    ArchiveTooLargeError,
    EmptyDocumentError,
    UnreadableDocumentError,
)
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.docx import DocxParser
from kanon.documents.parsing.limits import DEFAULT_LIMITS, ParseLimits
from tests.documents.files import docx_bytes
from tests.documents.golden import blocks_digest, golden_mismatch
from tests.documents.parsing.documents import (
    declare_member_size,
    new_docx,
    write_docx,
    write_zip,
)

POLICY = ("Backup policy",)
SCOPE = (*POLICY, "Scope")
RESTORE = (*SCOPE, "Restore testing")
INCIDENTS = ("Incident handling",)
MEBIBYTE = 1024 * 1024
# Written once by hand for these tests, not by python-docx, so that a python-docx upgrade is
# tested against the same bytes: its paragraphs, the four heading and list
# styles they name, and a table with an empty row.
FIXTURE: Final = Path(__file__).parent / "policy.docx"


def test_docx_fixture_gives_exactly_the_expected_blocks() -> None:
    assert DocxParser().parse(FIXTURE.read_bytes()) == [
        ParsedBlock("Issued by the operations team.", None, (), BlockKind.PARAGRAPH),
        ParsedBlock("Backup policy", None, POLICY, BlockKind.HEADING),
        ParsedBlock("Backups run every night.", None, POLICY, BlockKind.PARAGRAPH),
        ParsedBlock("Scope", None, SCOPE, BlockKind.HEADING),
        ParsedBlock("Restore testing", None, RESTORE, BlockKind.HEADING),
        ParsedBlock("Pick one system at random.", None, RESTORE, BlockKind.LIST_ITEM),
        ParsedBlock("Restore it to the test network.", None, RESTORE, BlockKind.LIST_ITEM),
        ParsedBlock("Step | Owner", None, RESTORE, BlockKind.TABLE_ROW),
        ParsedBlock("Restore | Operations", None, RESTORE, BlockKind.TABLE_ROW),
        ParsedBlock("Incident handling", None, INCIDENTS, BlockKind.HEADING),
        ParsedBlock("Report within 24 hours.", None, INCIDENTS, BlockKind.PARAGRAPH),
    ]


def test_a_directly_numbered_paragraph_is_a_list_item(tmp_path: Path) -> None:
    document = new_docx()
    paragraph = document.add_paragraph("Rotate the keys.")
    paragraph._p.get_or_add_pPr().get_or_add_numPr()  # numbering set on the paragraph itself
    path = write_docx(tmp_path / "numbered.docx", document)

    assert DocxParser().parse(path.read_bytes()) == [
        ParsedBlock("Rotate the keys.", None, (), BlockKind.LIST_ITEM)
    ]


def test_docx_zip_bomb_is_refused_before_python_docx_opens_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_to_open(*_args: object) -> None:
        pytest.fail("python-docx opened a file that the size check should have refused")

    monkeypatch.setattr(docx, "Document", refuse_to_open)
    over_the_limit = DEFAULT_LIMITS.max_docx_expanded_bytes + 1
    path = write_zip(
        tmp_path / "bomb.docx", {"[Content_Types].xml": 10, "word/document.xml": over_the_limit}
    )

    assert path.stat().st_size < 1024 * 1024
    with pytest.raises(ArchiveTooLargeError, match=r"64\.0\sMB"):
        DocxParser().parse(path.read_bytes())


def test_docx_whose_directory_understates_a_member_is_refused_without_expanding_it(
    tmp_path: Path,
) -> None:
    limits = ParseLimits(max_docx_expanded_bytes=MEBIBYTE)
    real_size = 64 * MEBIBYTE
    path = write_zip(
        tmp_path / "liar.docx", {"[Content_Types].xml": 10, "word/document.xml": real_size}
    )
    declare_member_size(path, "word/document.xml", 100)

    tracemalloc.start()
    try:
        with pytest.raises(ArchiveTooLargeError, match=r"1\.0\sMB"):
            DocxParser(limits).parse(path.read_bytes())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    # The member is never held whole: python-docx would have decompressed all 64 MiB at once.
    assert peak < 4 * MEBIBYTE


def test_docx_whose_member_differs_from_its_declared_size_is_refused_as_damaged(
    tmp_path: Path,
) -> None:
    path = write_zip(tmp_path / "liar.docx", {"[Content_Types].xml": 10, "word/document.xml": 1000})
    declare_member_size(path, "word/document.xml", 100)

    with pytest.raises(UnreadableDocumentError):
        DocxParser().parse(path.read_bytes())


def test_docx_with_no_text_is_refused_as_empty(tmp_path: Path) -> None:
    path = write_docx(tmp_path / "blank.docx", new_docx())

    with pytest.raises(EmptyDocumentError):
        DocxParser().parse(path.read_bytes())


def test_a_zip_that_is_not_a_word_package_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "broken.docx"
    path.write_bytes(docx_bytes())

    with pytest.raises(UnreadableDocumentError, match="DOCX"):
        DocxParser().parse(path.read_bytes())


def test_a_file_that_is_not_a_zip_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "plain.docx"
    path.write_bytes(b"not a zip archive")

    with pytest.raises(UnreadableDocumentError, match="DOCX"):
        DocxParser().parse(path.read_bytes())


# The digest of DocxParser's blocks for the policy fixture,
# under each PARSER_VERSION it has had.
GOLDEN_BLOCKS: Final = {"1": "93e7e28d7516f50e5567f203911c74f188dc0ac3b70d4a0bbe450988340b03b3"}


def test_the_fixture_gives_the_blocks_recorded_for_the_parser_version() -> None:
    blocks = DocxParser().parse(FIXTURE.read_bytes())

    mismatch = golden_mismatch(
        blocks_digest(blocks),
        GOLDEN_BLOCKS,
        DocxParser.version,
        "PARSER_VERSION in kanon/documents/parsing/docx.py",
    )
    assert mismatch is None, mismatch
