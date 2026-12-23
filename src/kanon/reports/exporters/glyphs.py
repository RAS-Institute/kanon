"""What the PDF writes for a character its bundled fonts cannot show.

No other font is ever used: which one a machine has would change the file (docs/ARCHITECTURE.md
constraint 9), and a character no font has would be an empty box nobody is told of. So a text is
made to hold only characters both bundled fonts have before it is laid out, with a visible marker
where one is missing, and the PDF says so.
"""

import struct
import unicodedata
from collections.abc import Collection, Iterator
from functools import cache
from pathlib import Path
from typing import Final

from django.utils.encoding import iri_to_uri
from pydantic import JsonValue

MARKER: Final = "\N{REPLACEMENT CHARACTER}"
_ZERO_WIDTH_JOINER: Final = "\N{ZERO WIDTH JOINER}"
_SKIN_TONES: Final = frozenset(map(chr, range(0x1F3FB, 0x1F400)))
# Characters with no shape of their own, which the layout applies or leaves out without a glyph:
# joiners, direction marks, the soft hyphen, variation selectors and tags. Tab and line breaks
# are white space of the page's source.
_NEEDS_NO_GLYPH: Final = frozenset("\t\n\r\u00ad\u034f\u061c\ufeff").union(
    *(
        map(chr, range(first, last + 1))
        for first, last in (
            (0x200B, 0x200F),
            (0x202A, 0x202E),
            (0x2060, 0x206F),
            (0xFE00, 0xFE0F),
            (0xE0000, 0xE0FFF),
        )
    )
)

# Fonts list them, but the layout has no glyph for them. Like any white space no font has, they
# are written as a space.
_SEPARATORS: Final = frozenset("\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}")
_SPELLINGS: Final = ("NFC", "NFD")


class MissingCharacters:
    """Rewrites text for a set of fonts and remembers whether it marked anything."""

    def __init__(self, fonts: Collection[Path]) -> None:
        in_every_font = frozenset.intersection(*map(characters_of, fonts))
        self._shown = _NEEDS_NO_GLYPH.union(in_every_font) - _SEPARATORS
        self.found = False

    def in_value(self, value: JsonValue) -> JsonValue:
        """The value with every string in it rewritten. An address under the key `url` is never
        marked, because it is a link too: it is written in ASCII, which is the same address."""
        if isinstance(value, str):
            return self.in_text(value)
        if isinstance(value, list):
            return [self.in_value(each) for each in value]
        if isinstance(value, dict):
            return {
                key: iri_to_uri(each)
                if key == "url" and isinstance(each, str)
                else self.in_value(each)
                for key, each in value.items()
            }
        return value

    def in_text(self, text: str) -> str:
        if self._shown.issuperset(text):
            return text
        return "".join(map(self._written, _clusters(text)))

    def _written(self, cluster: str) -> str:
        """The cluster, in an equivalent spelling where only that can be shown; else what of it
        can be shown if its first character can, and one marker for the rest."""
        for spelling in (cluster, *(unicodedata.normalize(form, cluster) for form in _SPELLINGS)):
            if self._shown.issuperset(spelling):
                return spelling
        if cluster.isspace():
            return " "
        self.found = True
        if cluster[0] not in self._shown:
            return MARKER
        return "".join(filter(self._shown.__contains__, cluster)) + MARKER


def _clusters(text: str) -> Iterator[str]:
    """The text cut into what a reader takes for one character: a character with the combining
    marks after it, and an emoji sequence whole."""
    start = 0
    for position in range(1, len(text)):
        if not _continues(text[position - 1], text[position]):
            yield text[start:position]
            start = position
    if text:
        yield text[start:]


def _continues(before: str, character: str) -> bool:
    if before == _ZERO_WIDTH_JOINER:
        return unicodedata.category(character) == "So"
    return (
        unicodedata.category(character).startswith("M")
        or character in _SKIN_TONES
        or character == _ZERO_WIDTH_JOINER
    )


# Where a TrueType file keeps the table of the characters it has (OpenType specification,
# `cmap`): the full-Unicode subtable is of platform 3, encoding 10, in format 12.
_FULL_UNICODE: Final = (3, 10)


@cache
def characters_of(font: Path) -> frozenset[str]:
    """The characters the font file has a glyph for."""
    data = font.read_bytes()
    (table_count,) = struct.unpack_from(">H", data, 4)
    tables = {
        tag: offset
        for tag, _, offset, _ in struct.iter_unpack(">4s3I", data[12 : 12 + 16 * table_count])
    }
    cmap = tables[b"cmap"]
    (subtable_count,) = struct.unpack_from(">H", data, cmap + 2)
    subtables = {
        (platform, encoding): cmap + offset
        for platform, encoding, offset in struct.iter_unpack(
            ">HHI", data[cmap + 4 : cmap + 4 + 8 * subtable_count]
        )
    }
    subtable = subtables[_FULL_UNICODE]
    (group_count,) = struct.unpack_from(">I", data, subtable + 12)
    groups = struct.iter_unpack(">3I", data[subtable + 16 : subtable + 16 + 12 * group_count])
    return frozenset(chr(code) for first, last, _ in groups for code in range(first, last + 1))
