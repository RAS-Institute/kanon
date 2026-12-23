"""The chunker: turns a document's parsed blocks into the passages that are embedded and reviewed.

A pure function of its input: no I/O, no Django, no clock, no randomness. The same blocks give the
same passages in the same order, so passages are derived data that can be rebuilt from the uploaded
file and `CHUNKER_VERSION` (docs/ARCHITECTURE.md section 4, constraint 9).
"""

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon_catalogue.normalise import normalise

# Part of the embedding space fingerprint: vectors of passages cut by another
# version are never mixed with these, and each passage records it (its generation). Bump
# it on any change to the output for the same input; the golden test in
# `tests/documents/test_chunking.py` fails until it is bumped.
# 2: `text_hash` ignores soft hyphens, as the catalogue's normalisation does.
CHUNKER_VERSION = "2"

# A sentence ends at '.', '!' or '?' followed by whitespace. Abbreviations ("e.g. ") also match;
# that only moves a cut inside an over-long block, and no word is lost or repeated.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class PassageDraft:
    """A passage before it is stored: its text, where it comes from, and the hash of its text.

    `ordinal` counts from 1 in reading order; for a document with neither pages nor headings it
    is the only reference a person has. `page_start` and `page_end` are None for formats without
    pages. `heading_path` is outermost first and empty when the text sits under no heading.
    """

    ordinal: int
    text: str
    heading_path: tuple[str, ...]
    page_start: int | None
    page_end: int | None
    text_hash: str


@dataclass(frozen=True)
class _Unit:
    """The smallest piece the chunker moves: a whole block, or one sentence of a long block.

    `block` is the index of the block it came from: units of one block are rejoined with a space,
    units of different blocks with a line break.
    """

    text: str
    page: int | None
    block: int

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class _Section:
    """The blocks under one heading, up to the next heading. `heading` is None before the first
    heading of a document, and for formats without headings."""

    heading_path: tuple[str, ...]
    heading: _Unit | None
    body: list[_Unit] = field(default_factory=list)


def chunk(
    blocks: Sequence[ParsedBlock],
    *,
    target_words: int = 180,
    max_words: int = 260,
    min_words: int = 40,
) -> list[PassageDraft]:
    """Cut `blocks` into passages that never cross a heading boundary.

    Within a section, blocks are packed until the next would take a passage past `target_words`;
    a block longer than `max_words` is first split at sentence ends. A passage under `min_words`
    joins the passage before it in the same section, if there is one. A heading's text opens the
    first passage of its section.
    """
    groups: list[tuple[tuple[str, ...], list[_Unit]]] = []
    for section in _sections(blocks, max_words):
        packed = _merge_short(_pack(section.body, target_words), min_words)
        # The heading joins after packing, so its words count toward neither the target nor the
        # minimum: counted, a long heading could push the first block into a passage of its own.
        if section.heading is not None:
            packed = [[section.heading, *packed[0]], *packed[1:]] if packed else [[section.heading]]
        groups.extend((section.heading_path, group) for group in packed)
    return [
        _draft(ordinal, heading_path, group)
        for ordinal, (heading_path, group) in enumerate(groups, start=1)
    ]


def _sections(blocks: Sequence[ParsedBlock], max_words: int) -> list[_Section]:
    """Group blocks into sections: a heading block, or a change of heading path, opens one."""
    sections: list[_Section] = []
    for index, block in enumerate(blocks):
        if not block.text.strip():
            continue
        if block.kind is BlockKind.HEADING:
            sections.append(_Section(block.heading_path, _Unit(block.text, block.page, index)))
            continue
        if not sections or block.heading_path != sections[-1].heading_path:
            sections.append(_Section(block.heading_path, None))
        sections[-1].body.extend(_units(block, index, max_words))
    return sections


def _units(block: ParsedBlock, index: int, max_words: int) -> list[_Unit]:
    """The block whole, or, when it is longer than `max_words`, its sentences.

    A single sentence still longer than `max_words` (a table cell, text without punctuation) is
    cut every `max_words` words, so that no passage grows without bound.
    """
    if len(block.text.split()) <= max_words:
        return [_Unit(block.text, block.page, index)]
    return [
        _Unit(piece, block.page, index)
        for sentence in _SENTENCE_END.split(block.text.strip())
        for piece in _word_runs(sentence, max_words)
    ]


def _word_runs(sentence: str, max_words: int) -> list[str]:
    words = sentence.split()
    if len(words) <= max_words:
        return [sentence]
    return [" ".join(words[start : start + max_words]) for start in range(0, len(words), max_words)]


def _pack(units: Iterable[_Unit], target_words: int) -> list[list[_Unit]]:
    """Fill each group in order until the next unit would take it past `target_words`.

    A group always takes its first unit, so a unit longer than the target is a group of its own.
    """
    groups: list[list[_Unit]] = []
    words = 0
    for unit in units:
        if groups and words + unit.words <= target_words:
            groups[-1].append(unit)
            words += unit.words
        else:
            groups.append([unit])
            words = unit.words
    return groups


def _merge_short(groups: list[list[_Unit]], min_words: int) -> list[list[_Unit]]:
    """Fold each group under `min_words` into the group before it; the first one is kept."""
    merged: list[list[_Unit]] = []
    for group in groups:
        if merged and sum(unit.words for unit in group) < min_words:
            merged[-1] = [*merged[-1], *group]
        else:
            merged.append(group)
    return merged


def _draft(ordinal: int, heading_path: tuple[str, ...], group: Sequence[_Unit]) -> PassageDraft:
    text = _join(group)
    pages = [unit.page for unit in group if unit.page is not None]
    return PassageDraft(
        ordinal=ordinal,
        text=text,
        heading_path=heading_path,
        page_start=pages[0] if pages else None,
        page_end=pages[-1] if pages else None,
        text_hash=passage_text_hash(text),
    )


def _join(group: Sequence[_Unit]) -> str:
    parts = [group[0].text.strip()]
    for previous, unit in pairwise(group):
        parts.append(" " if unit.block == previous.block else "\n")
        parts.append(unit.text.strip())
    return "".join(parts)


def passage_text_hash(text: str) -> str:
    """A passage's `text_hash`: the SHA-256 of its text in the normalised form the catalogue
    hashes too (`kanon_catalogue.normalise`): Unicode NFC, soft hyphens removed, each run of
    whitespace collapsed to one space, no leading or trailing whitespace. Two passages that a
    reader cannot tell apart hash alike."""
    return hashlib.sha256(normalise(text).encode()).hexdigest()
