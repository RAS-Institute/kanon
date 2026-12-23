"""The PDF parser: pages, paragraphs, running headers and footers, hyphenation, refusals."""

from pathlib import Path
from typing import Final

import pytest

from kanon.documents.errors import (
    EmptyDocumentError,
    EncryptedDocumentError,
    NoTextLayerError,
    TooManyPagesError,
    UnreadableDocumentError,
)
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.limits import ParseLimits
from kanon.documents.parsing.pdf import PdfParser
from tests.documents.golden import blocks_digest, golden_mismatch
from tests.documents.parsing.documents import PdfLine, write_encrypted_pdf, write_pdf

HEADER: PdfLine = (800, "Example Ltd - Backup policy")
FOOTER: PdfLine = (40, "Internal use only")

TWO_PAGES: list[list[PdfLine]] = [
    [
        HEADER,
        (760, "Backups are taken every night and kept"),
        (746, "for thirty days. Restores are tested quar-"),
        (732, "terly by the operations team."),
        (700, "Each restore is recorded in the change log."),
        FOOTER,
    ],
    [
        HEADER,
        (760, "Copies are stored in a second data centre."),
        (728, "Access to backups requires two people."),
        FOOTER,
    ],
]


def _paragraph(text: str, page: int) -> ParsedBlock:
    return ParsedBlock(text, page, (), BlockKind.PARAGRAPH)


def test_two_page_pdf_gives_paragraphs_with_their_pages_and_no_running_lines(
    tmp_path: Path,
) -> None:
    path = write_pdf(tmp_path / "policy.pdf", TWO_PAGES)

    assert PdfParser().parse(path.read_bytes()) == [
        _paragraph(
            "Backups are taken every night and kept for thirty days. "
            "Restores are tested quarterly by the operations team.",
            1,
        ),
        _paragraph("Each restore is recorded in the change log.", 1),
        _paragraph("Copies are stored in a second data centre.", 2),
        _paragraph("Access to backups requires two people.", 2),
    ]


def test_a_line_on_only_one_of_two_pages_is_kept(tmp_path: Path) -> None:
    pages = [[HEADER, (760, "Backups are taken every night.")], [(760, "Restores are tested.")]]
    path = write_pdf(tmp_path / "policy.pdf", pages)

    assert [block.text for block in PdfParser().parse(path.read_bytes())] == [
        HEADER[1],
        "Backups are taken every night.",
        "Restores are tested.",
    ]


def test_a_one_page_pdf_keeps_every_line(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "policy.pdf", [TWO_PAGES[0]])

    texts = [block.text for block in PdfParser().parse(path.read_bytes())]

    assert (texts[0], texts[-1]) == (HEADER[1], FOOTER[1])


def test_a_hyphen_before_an_upper_case_line_is_kept(tmp_path: Path) -> None:
    pages = [[(760, "Run the check-"), (746, "List before each restore.")]]
    path = write_pdf(tmp_path / "policy.pdf", pages)

    assert PdfParser().parse(path.read_bytes()) == [
        _paragraph("Run the check- List before each restore.", 1)
    ]


def test_pdf_without_text_raises_no_text_layer(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [[(760, "p. 1")], []])

    with pytest.raises(NoTextLayerError, match="no text layer"):
        PdfParser().parse(path.read_bytes())


def test_pdf_whose_only_text_is_running_lines_is_refused_as_empty(tmp_path: Path) -> None:
    page = [HEADER, FOOTER]
    path = write_pdf(tmp_path / "covers.pdf", [page, page])

    with pytest.raises(EmptyDocumentError):
        PdfParser().parse(path.read_bytes())


def test_pdf_with_no_pages_is_refused_as_empty(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "nothing.pdf", [])

    with pytest.raises(EmptyDocumentError):
        PdfParser().parse(path.read_bytes())


def test_encrypted_pdf_raises_encrypted_document(tmp_path: Path) -> None:
    path = write_encrypted_pdf(tmp_path / "locked.pdf", TWO_PAGES)

    with pytest.raises(EncryptedDocumentError, match="protected"):
        PdfParser().parse(path.read_bytes())


def test_pdf_over_the_page_limit_is_refused(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "policy.pdf", TWO_PAGES)

    with pytest.raises(TooManyPagesError, match="more than 1 pages"):
        PdfParser(ParseLimits(max_pages=1)).parse(path.read_bytes())


def test_a_damaged_pdf_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "damaged.pdf"
    path.write_bytes(b"%PDF-1.4\nnot really a pdf")

    with pytest.raises(UnreadableDocumentError, match="PDF"):
        PdfParser().parse(path.read_bytes())


# The digest of PdfParser's blocks for the two-page fixture,
# under each PARSER_VERSION it has had.
GOLDEN_BLOCKS: Final = {"1": "327fadd30e73261e6c6ea03feb1de406d261e32a5fc74a7d74b470530b215bd3"}


def test_the_fixture_gives_the_blocks_recorded_for_the_parser_version(tmp_path: Path) -> None:
    blocks = PdfParser().parse(write_pdf(tmp_path / "policy.pdf", TWO_PAGES).read_bytes())

    mismatch = golden_mismatch(
        blocks_digest(blocks),
        GOLDEN_BLOCKS,
        PdfParser.version,
        "PARSER_VERSION in kanon/documents/parsing/pdf.py",
    )
    assert mismatch is None, mismatch
