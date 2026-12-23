"""Markdown parser (markdown-it-py, CommonMark with tables): ATX and Setext headings set the
heading path; paragraphs, list items, table rows and code blocks become blocks; raw HTML is
dropped. Markdown has no pages, so `page` is None."""

import io
from collections.abc import Callable, Iterator, Sequence
from typing import Final

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.token import Token

from kanon.documents.errors import TooManyBlocksError, UnreadableDocumentError
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.headings import HeadingTrail
from kanon.documents.parsing.limits import DEFAULT_LIMITS, ParseLimits, bounded_blocks

# The version of this parser's output. A document's passages are derived
# from the parser's blocks as well as the chunker's cuts, so each passage records the version of
# both, and a document read again under a new version gets a new generation of passages. Bump it
# on any change to the blocks for the same file, including one that comes from upgrading the
# library this parser uses; the golden test in `tests/documents/parsing/test_markdown.py` fails
# until it is bumped.
PARSER_VERSION: Final = "1"

_CELL_SEPARATOR: Final = " | "
# Inline tokens whose content is text a reader sees. Raw inline HTML is left out; so is an
# image, whose alt text is a description, not the document's words.
_INLINE_TEXT: Final = frozenset({"text", "code_inline"})
_INLINE_BREAKS: Final = frozenset({"softbreak", "hardbreak"})
# Block tokens that each become at most one block (`_BlockReader`).
_BLOCK_OPENERS: Final = frozenset(
    {"paragraph_open", "heading_open", "tr_open", "fence", "code_block"}
)
_BUDGET_KEY: Final = "kanon_block_budget"


class MarkdownParser:
    version: Final = PARSER_VERSION

    def __init__(self, limits: ParseLimits = DEFAULT_LIMITS) -> None:
        self._limits = limits
        # html=True so that raw HTML is recognised as such, and then dropped, rather than kept
        # as paragraph text.
        self._markdown = MarkdownIt("commonmark", {"html": True}).enable("table")
        # First of the block rules, so that it runs at the start of every block.
        self._markdown.block.ruler.before("table", _BUDGET_KEY, _stop_past_block_limit)

    def parse(self, content: bytes) -> list[ParsedBlock]:
        try:
            # Read as a text file is, newlines translated, so that the blocks are those that
            # reading the file by its path gave.
            source = io.TextIOWrapper(io.BytesIO(content), encoding="utf-8").read()
        except UnicodeDecodeError:
            raise UnreadableDocumentError("Markdown") from None
        tokens = self._markdown.parse(source, {_BUDGET_KEY: _BlockBudget(self._limits.max_blocks)})
        return bounded_blocks(_BlockReader().read(tokens), self._limits)


class _BlockBudget:
    """Stops markdown-it's block stage once it has opened more blocks than the limit.

    markdown-it builds the token list of the whole file before any block is read from it, at
    about 1.7 kB a paragraph, so a 2 MB file of short paragraphs took 1.2 GB before the block
    limit could refuse it. Counted while the tokens are made, the limit stops that stage
    early. A token counted here may give no block (a paragraph holding only an image), so this
    count is an upper bound; `bounded_blocks` counts the blocks themselves. A table's rows are
    all made by one rule call, which the memory limit of the parsing process bounds instead.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._counted_tokens = 0
        self._openers = 0

    def count(self, tokens: Sequence[Token]) -> None:
        new_tokens = tokens[self._counted_tokens :]
        self._openers += sum(1 for token in new_tokens if token.type in _BLOCK_OPENERS)
        self._counted_tokens = len(tokens)
        if self._openers > self._limit:
            raise TooManyBlocksError(self._limit)


def _stop_past_block_limit(
    state: StateBlock,
    _start_line: int,
    _end_line: int,
    _silent: bool,  # noqa: FBT001 -- markdown-it calls every block rule with this signature
) -> bool:
    """A block rule that matches nothing: it only counts what the rules before it made."""
    budget: _BlockBudget = state.env[_BUDGET_KEY]
    budget.count(state.tokens)
    return False


class _BlockReader:
    """Turns markdown-it's flat token stream into blocks, one at a time.

    An `inline` token holds the text of the block token just before it (a heading, a
    paragraph, a table cell), so each inline token is read in the light of its opener.
    """

    def __init__(self) -> None:
        self._trail = HeadingTrail()
        self._list_depth = 0
        self._row: list[str] | None = None

    def read(self, tokens: Sequence[Token]) -> Iterator[ParsedBlock]:
        opener: Token | None = None
        for token in tokens:
            if token.type == "inline" and opener is not None:
                block = self._inline(opener, _inline_text(token))
            else:
                handler = _HANDLERS.get(token.type)
                block = None if handler is None else handler(self, token)
            if block is not None:
                yield block
            opener = token

    def _inline(self, opener: Token, text: str) -> ParsedBlock | None:
        if opener.type == "heading_open" and text:
            path = self._trail.enter(int(opener.tag[1:]), text)
            return ParsedBlock(text, None, path, BlockKind.HEADING)
        if opener.type in {"th_open", "td_open"} and self._row is not None:
            self._row.append(text)
        elif opener.type == "paragraph_open" and text:
            kind = BlockKind.LIST_ITEM if self._list_depth else BlockKind.PARAGRAPH
            return self._block(text, kind)
        return None

    def _block(self, text: str, kind: BlockKind) -> ParsedBlock:
        return ParsedBlock(text, None, self._trail.path, kind)

    def _open_list_item(self, _token: Token) -> None:
        self._list_depth += 1

    def _close_list_item(self, _token: Token) -> None:
        self._list_depth -= 1

    def _open_row(self, _token: Token) -> None:
        self._row = []

    def _close_row(self, _token: Token) -> ParsedBlock | None:
        row, self._row = self._row, None
        if row is not None and any(row):
            return self._block(_CELL_SEPARATOR.join(row), BlockKind.TABLE_ROW)
        return None

    def _code(self, token: Token) -> ParsedBlock | None:
        if token.content.strip():
            return self._block(token.content.strip("\n"), BlockKind.PARAGRAPH)
        return None


# Token types not listed (html_block among them) produce no block.
_HANDLERS: Final[dict[str, Callable[[_BlockReader, Token], ParsedBlock | None]]] = {
    "list_item_open": _BlockReader._open_list_item,
    "list_item_close": _BlockReader._close_list_item,
    "tr_open": _BlockReader._open_row,
    "tr_close": _BlockReader._close_row,
    "fence": _BlockReader._code,
    "code_block": _BlockReader._code,
}


def _inline_text(token: Token) -> str:
    parts = [
        child.content if child.type in _INLINE_TEXT else " "
        for child in token.children or ()
        if child.type in _INLINE_TEXT or child.type in _INLINE_BREAKS
    ]
    return " ".join("".join(parts).split())
