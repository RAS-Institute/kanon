"""PDF parser (pypdf): text per page, split into paragraphs, with running headers and footers
removed.

PDF has no reliable structure for headings, so none is guessed: every block is a paragraph
with an empty heading path, and its page is its locator.
"""

import io
import re
from collections import Counter
from collections.abc import Iterator
from typing import Final

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from kanon.documents.errors import (
    EmptyDocumentError,
    EncryptedDocumentError,
    NoTextLayerError,
    UnreadableDocumentError,
)
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.limits import (
    DEFAULT_LIMITS,
    ParseLimits,
    bounded_blocks,
    check_page_count,
)

# The version of this parser's output. A document's passages are derived
# from the parser's blocks as well as the chunker's cuts, so each passage records the version of
# both, and a document read again under a new version gets a new generation of passages. Bump it
# on any change to the blocks for the same file, including one that comes from upgrading the
# library this parser uses; the golden test in `tests/documents/parsing/test_pdf.py` fails
# until it is bumped.
PARSER_VERSION: Final = "1"

# Below this many non-blank characters per page on average, the pages are taken to be scanned
# images without a text layer (no OCR, and no silent empty result).
MIN_CHARACTERS_PER_PAGE: Final = 20

# A line ending in a letter and a hyphen, continued by a line that starts in lower case, is one
# word broken across the line ("quar-" / "terly").
_HYPHEN_AT_END: Final = re.compile(r"[^\W\d_]-$")

# A line "repeats" when it is on two pages at least.
_MIN_REPEATS: Final = 2

type Lines = list[str]
type LineKey = tuple[str, int, str]


class PdfParser:
    version: Final = PARSER_VERSION

    def __init__(self, limits: ParseLimits = DEFAULT_LIMITS) -> None:
        self._limits = limits

    def parse(self, content: bytes) -> list[ParsedBlock]:
        pages = self._page_lines(_open(content))
        _require_text_layer(pages)
        running = _running_lines(pages)
        blocks = (
            ParsedBlock(paragraph, number, (), BlockKind.PARAGRAPH)
            for number, lines in enumerate(pages, start=1)
            for paragraph in _paragraphs(_without_running_lines(lines, running))
        )
        return bounded_blocks(blocks, self._limits)

    def _page_lines(self, reader: PdfReader) -> list[Lines]:
        check_page_count(len(reader.pages), self._limits)
        try:
            # Layout mode keeps vertical gaps as blank lines; plain mode drops them, and with
            # them the only sign of where a paragraph ends.
            texts = [page.extract_text(extraction_mode="layout") for page in reader.pages]
        except PyPdfError:
            raise UnreadableDocumentError("PDF") from None
        return [[" ".join(line.split()) for line in text.splitlines()] for text in texts]


def _open(content: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(content))
    except PyPdfError:
        raise UnreadableDocumentError("PDF") from None
    if reader.is_encrypted:
        raise EncryptedDocumentError
    return reader


def _require_text_layer(pages: list[Lines]) -> None:
    if not pages:
        raise EmptyDocumentError
    characters = sum(len(line.replace(" ", "")) for lines in pages for line in lines)
    if characters < MIN_CHARACTERS_PER_PAGE * len(pages):
        raise NoTextLayerError


def _positions(lines: Lines) -> Iterator[tuple[int, LineKey]]:
    """Each non-blank line's index in `lines`, with its position counted from the top and from
    the bottom of the page's text."""
    filled = [index for index, line in enumerate(lines) if line]
    for rank, index in enumerate(filled):
        yield index, ("top", rank, lines[index])
        yield index, ("bottom", len(filled) - 1 - rank, lines[index])


def _running_lines(pages: list[Lines]) -> set[LineKey]:
    """Lines that repeat at the same position on more than half the pages, and on two at
    least: running headers and footers. A one-page document has none."""
    counts = Counter(key for lines in pages for key in {key for _, key in _positions(lines)})
    return {
        key for key, count in counts.items() if count >= _MIN_REPEATS and count * 2 > len(pages)
    }


def _without_running_lines(lines: Lines, running: set[LineKey]) -> Lines:
    """The page's lines, a running header or footer blanked so that it also ends a paragraph."""
    dropped = {index for index, key in _positions(lines) if key in running}
    return ["" if index in dropped else line for index, line in enumerate(lines)]


def _paragraphs(lines: Lines) -> Iterator[str]:
    """Runs of non-blank lines, each joined into one paragraph."""
    current: Lines = []
    for line in [*lines, ""]:
        if line:
            current.append(line)
        elif current:
            yield _join_lines(current)
            current = []


def _join_lines(lines: Lines) -> str:
    text = lines[0]
    for line in lines[1:]:
        if _HYPHEN_AT_END.search(text) and line[0].islower():
            text = text[:-1] + line
        else:
            text = f"{text} {line}"
    return text
