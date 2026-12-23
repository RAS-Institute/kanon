"""Where each passage sits in its document's full extracted text: `char_start` and `char_end`.

The full text is the blocks' text joined in order by a blank line ("\\n\\n"). A passage's span
runs from the first character of its first word to the last character of its last word in that
text, so `full_text[char_start:char_end]` holds the passage's words in order, separated by the
whitespace the blocks had (the passage itself joins blocks with a single line break).

This is what `Passage.char_start` and `char_end` mean. It is kept here, apart from the chunker, so
that `chunk()` is not asked to track offsets.

The spans are found by walking words: the chunker keeps every word of the blocks once and in
order (tested in `tests/documents/test_chunking.py`), so the passages' words, in order, are the
full text's words.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from kanon.documents.chunking import PassageDraft
from kanon.documents.errors import PassageSpanError
from kanon.documents.parsing.blocks import ParsedBlock

BLOCK_SEPARATOR = "\n\n"

_WORD = re.compile(r"\S+")


@dataclass(frozen=True)
class Span:
    char_start: int
    char_end: int


def full_text(blocks: Sequence[ParsedBlock]) -> str:
    return BLOCK_SEPARATOR.join(block.text for block in blocks)


def spans_of(passages: Sequence[PassageDraft], blocks: Sequence[ParsedBlock]) -> list[Span]:
    """One span per passage, in the passages' order.

    Raises `PassageSpanError` if a passage's words are not the next words of the full text,
    which would mean the chunker lost, repeated or reordered a word.
    """
    text = full_text(blocks)
    words = list(_WORD.finditer(text))
    spans: list[Span] = []
    position = 0
    for passage in passages:
        passage_words = passage.text.split()
        matched = words[position : position + len(passage_words)]
        if not passage_words or [word.group() for word in matched] != passage_words:
            raise PassageSpanError(passage.ordinal)
        spans.append(Span(matched[0].start(), matched[-1].end()))
        position += len(passage_words)
    return spans
