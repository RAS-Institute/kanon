"""The parser registry fails closed; the block limit and the stored-text check apply to every
parser."""

from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path

import pytest

from kanon.documents.errors import NoParserError, TooManyBlocksError, UnstorableCharacterError
from kanon.documents.models import MediaType
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.docx import DocxParser
from kanon.documents.parsing.limits import ParseLimits, bounded_blocks
from kanon.documents.parsing.markdown import MarkdownParser
from kanon.documents.parsing.pdf import PdfParser
from kanon.documents.parsing.registry import parser_for, parser_version_for
from tests.documents.parsing.documents import new_docx, write_docx, write_pdf


@pytest.mark.parametrize(
    ("media_type", "parser_class"),
    [
        (MediaType.PDF, PdfParser),
        (MediaType.DOCX, DocxParser),
        (MediaType.MARKDOWN, MarkdownParser),
    ],
)
def test_each_accepted_media_type_has_its_parser(
    media_type: MediaType, parser_class: type[object]
) -> None:
    assert isinstance(parser_for(media_type), parser_class)


def test_registry_covers_every_media_type_upload_accepts() -> None:
    for media_type in MediaType.values:
        parser_for(media_type)


def test_an_unknown_media_type_fails_closed() -> None:
    with pytest.raises(NoParserError, match="text/html"):
        parser_for("text/html")
    with pytest.raises(NoParserError, match="text/html"):
        parser_version_for("text/html")


def test_the_version_of_a_media_type_is_its_parsers_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PdfParser, "version", "next")

    assert parser_version_for(MediaType.PDF) == "next"


def three_paragraph_markdown(path: Path) -> Path:
    path.write_text("First.\n\nSecond.\n\nThird.\n", encoding="utf-8")
    return path


def three_paragraph_docx(path: Path) -> Path:
    document = new_docx()
    for text in ("First.", "Second.", "Third."):
        document.add_paragraph(text)
    return write_docx(path, document)


def three_paragraph_pdf(path: Path) -> Path:
    lines = [(760, "First paragraph of the page."), (700, "Second one."), (640, "Third one.")]
    return write_pdf(path, [lines])


@pytest.mark.parametrize(
    ("parser_class", "write", "name"),
    [
        (MarkdownParser, three_paragraph_markdown, "long.md"),
        (DocxParser, three_paragraph_docx, "long.docx"),
        (PdfParser, three_paragraph_pdf, "long.pdf"),
    ],
)
def test_every_parser_refuses_a_document_over_the_block_limit(
    tmp_path: Path,
    parser_class: type[MarkdownParser | DocxParser | PdfParser],
    write: Callable[[Path], Path],
    name: str,
) -> None:
    path = write(tmp_path / name)
    assert len(parser_class().parse(path.read_bytes())) == 3

    with pytest.raises(TooManyBlocksError, match="more than 2 paragraphs"):
        parser_class(ParseLimits(max_blocks=2)).parse(path.read_bytes())


def block(text: str, *heading_path: str) -> ParsedBlock:
    return ParsedBlock(text, None, heading_path, BlockKind.PARAGRAPH)


def test_blocks_past_the_limit_are_refused_before_the_next_one_is_produced() -> None:
    def endless_blocks() -> Iterator[ParsedBlock]:
        for number in count(1):
            if number > 4:
                pytest.fail("a block past the first one over the limit was produced")
            yield block(f"Paragraph {number}.")

    with pytest.raises(TooManyBlocksError):
        bounded_blocks(endless_blocks(), ParseLimits(max_blocks=3))


@pytest.mark.parametrize(
    "unstorable",
    [block("Backups are tested\x00 monthly."), block("Backups.", "Policy", "Rest\x00ore")],
)
def test_a_block_holding_a_null_character_is_refused(unstorable: ParsedBlock) -> None:
    with pytest.raises(UnstorableCharacterError, match="null character"):
        bounded_blocks([block("Fine."), unstorable], ParseLimits())


def test_blocks_within_the_limit_come_back_in_order() -> None:
    blocks = [block("One."), block("Two.")]

    assert bounded_blocks(iter(blocks), ParseLimits(max_blocks=2)) == blocks
