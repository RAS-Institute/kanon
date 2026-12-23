"""The chunker: parsed blocks in, passages out, by the chunking rules.

The blocks are built here, not parsed from files, so these tests hold the chunker to its rules
whatever the parsers do.
"""

import hashlib
import json
import random
import subprocess
import sys
import unicodedata
from itertools import count
from typing import Final

import pytest

from kanon.documents.chunking import CHUNKER_VERSION, PassageDraft, chunk
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon_catalogue.normalise import normalise
from tests.documents.golden import golden_mismatch, passages_digest

_serial = count()


def words(number: int) -> str:
    """`number` words no other call returns, so a lost or repeated word is visible."""
    return " ".join(f"w{next(_serial)}" for _ in range(number))


def sentences(number: int, length: int) -> str:
    return " ".join(f"{words(length)}." for _ in range(number))


def paragraph(text: str, *path: str, page: int | None = None) -> ParsedBlock:
    return ParsedBlock(text, page, path, BlockKind.PARAGRAPH)


def heading(*path: str, page: int | None = None) -> ParsedBlock:
    """A heading block; by C1's convention its path ends with its own text."""
    return ParsedBlock(path[-1], page, path, BlockKind.HEADING)


def word_count(passage: PassageDraft) -> int:
    return len(passage.text.split())


# --- Rules, one table each ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("block_words", "expected_passage_words"),
    [
        pytest.param([80, 90], [170], id="blocks that fit the target share a passage"),
        pytest.param([90, 90], [180], id="a passage may reach the target exactly"),
        pytest.param([100, 100], [100, 100], id="the block that would pass the target starts anew"),
        pytest.param([60, 60, 60, 60], [180, 60], id="packing continues block after block"),
        pytest.param([200, 50], [200, 50], id="a block over the target but under the maximum"),
    ],
)
def test_blocks_of_a_section_are_packed_up_to_the_target(
    block_words: list[int], expected_passage_words: list[int]
) -> None:
    passages = chunk([paragraph(words(number)) for number in block_words])

    assert [word_count(passage) for passage in passages] == expected_passage_words


@pytest.mark.parametrize(
    ("block_words", "expected_passage_words"),
    [
        pytest.param([170, 20], [190], id="a short tail joins the passage before it"),
        pytest.param([170, 39], [209], id="one word under the minimum is merged"),
        pytest.param([170, 40], [170, 40], id="a passage at the minimum stands alone"),
        pytest.param([20], [20], id="a short passage with nothing before it is kept"),
    ],
)
def test_a_passage_under_the_minimum_joins_the_previous_one(
    block_words: list[int], expected_passage_words: list[int]
) -> None:
    passages = chunk([paragraph(words(number)) for number in block_words])

    assert [word_count(passage) for passage in passages] == expected_passage_words


def test_a_short_passage_is_not_merged_across_a_heading() -> None:
    passages = chunk(
        [
            heading("Backup policy"),
            paragraph(words(170), "Backup policy"),
            heading("Restore testing"),
            paragraph(words(10), "Restore testing"),
        ]
    )

    assert [passage.heading_path for passage in passages] == [
        ("Backup policy",),
        ("Restore testing",),
    ]
    assert [word_count(passage) for passage in passages] == [172, 12]


def test_a_new_heading_closes_the_passage_even_when_both_sections_are_short() -> None:
    passages = chunk(
        [
            heading("Scope"),
            paragraph("All systems.", "Scope"),
            heading("Scope", "Exclusions"),
            paragraph("None.", "Scope", "Exclusions"),
        ]
    )

    assert [passage.text for passage in passages] == ["Scope\nAll systems.", "Exclusions\nNone."]
    assert [passage.heading_path for passage in passages] == [("Scope",), ("Scope", "Exclusions")]


def test_a_change_of_heading_path_without_a_heading_block_closes_the_passage() -> None:
    passages = chunk([paragraph("First.", "A"), paragraph("Second.", "B")])

    assert [passage.heading_path for passage in passages] == [("A",), ("B",)]


@pytest.mark.parametrize(
    "blocks",
    [
        pytest.param(
            [heading("Backup policy"), paragraph("Nightly.", "Backup policy")],
            id="heading and a short body",
        ),
        pytest.param(
            [heading("Backup policy"), paragraph(words(250), "Backup policy")],
            id="heading and a body near the maximum",
        ),
    ],
)
def test_a_heading_opens_the_first_passage_of_its_section(blocks: list[ParsedBlock]) -> None:
    passages = chunk(blocks)

    assert len(passages) == 1
    assert passages[0].text.startswith("Backup policy\n")


def test_only_the_first_passage_of_a_section_carries_the_heading() -> None:
    passages = chunk(
        [heading("Backup policy"), *(paragraph(words(100), "Backup policy") for _ in range(3))]
    )

    assert len(passages) == 3
    assert passages[0].text.startswith("Backup policy\n")
    assert not any("Backup policy" in passage.text for passage in passages[1:])


def test_a_heading_with_no_text_under_it_is_a_passage_of_its_own() -> None:
    passages = chunk(
        [
            heading("Policies"),
            heading("Policies", "Backup"),
            paragraph("Daily.", "Policies", "Backup"),
        ]
    )

    assert [passage.text for passage in passages] == ["Policies", "Backup\nDaily."]


def test_a_block_longer_than_the_maximum_is_split_at_sentence_ends() -> None:
    long_block = sentences(10, 30)  # 300 words in ten sentences of 30

    passages = chunk([paragraph(long_block)])

    assert [word_count(passage) for passage in passages] == [180, 120]
    assert all(passage.text.endswith(".") for passage in passages)


def test_a_block_at_the_maximum_is_not_split() -> None:
    passages = chunk([paragraph(sentences(10, 26))])  # 260 words

    assert [word_count(passage) for passage in passages] == [260]


def test_a_sentence_longer_than_the_maximum_is_cut_at_the_maximum() -> None:
    passages = chunk([paragraph(words(600))])

    assert [word_count(passage) for passage in passages] == [260, 260, 80]


def test_lines_of_one_block_rejoin_with_a_space_and_blocks_with_a_line_break() -> None:
    first, second = "One. " * 300, "Two."

    passages = chunk([paragraph(first.strip()), paragraph(second)], target_words=400)

    assert passages[0].text == first.strip() + "\nTwo."


# --- Locators -------------------------------------------------------------------------------


def test_a_passage_spanning_two_pages_records_its_first_and_last_page() -> None:
    passages = chunk([paragraph(words(60), page=4), paragraph(words(60), page=5)])

    assert [(passage.page_start, passage.page_end) for passage in passages] == [(4, 5)]


def test_a_passage_on_one_page_starts_and_ends_on_it() -> None:
    passages = chunk([paragraph(words(150), page=4), paragraph(words(150), page=5)])

    assert [(passage.page_start, passage.page_end) for passage in passages] == [(4, 4), (5, 5)]


def test_every_passage_of_a_pdf_has_a_page() -> None:
    blocks = [paragraph(words(70), page=page) for page in (1, 1, 2, 3, 3, 3)]

    passages = chunk(blocks)

    assert passages
    assert all(passage.page_start is not None for passage in passages)
    assert all(passage.page_end is not None for passage in passages)


def test_every_passage_of_a_document_with_headings_has_its_heading_path() -> None:
    passages = chunk(
        [
            heading("Backup policy"),
            paragraph(words(200), "Backup policy"),
            heading("Backup policy", "Restore testing"),
            paragraph(words(200), "Backup policy", "Restore testing"),
        ]
    )

    assert [passage.heading_path for passage in passages] == [
        ("Backup policy",),
        ("Backup policy", "Restore testing"),
    ]
    assert all(passage.page_start is None for passage in passages)


def test_a_document_without_headings_or_pages_is_referenced_by_ordinal() -> None:
    passages = chunk([paragraph(words(150)) for _ in range(3)])

    assert [passage.ordinal for passage in passages] == [1, 2, 3]
    assert all(passage.heading_path == () for passage in passages)


# --- Text hash ------------------------------------------------------------------------------


def test_the_text_hash_is_sha256_of_the_normalised_text() -> None:
    (passage,) = chunk([paragraph("Backups  run\tnightly.")])

    assert passage.text_hash == hashlib.sha256(b"Backups run nightly.").hexdigest()


def test_texts_a_reader_cannot_tell_apart_hash_alike() -> None:
    composed = unicodedata.normalize("NFC", "Sauvegarde régulière.")
    decomposed = unicodedata.normalize("NFD", composed)

    (first,) = chunk([paragraph(composed)])
    (second,) = chunk([paragraph(decomposed.replace(" ", "   "))])

    assert first.text != second.text
    assert first.text_hash == second.text_hash


def test_a_soft_hyphen_does_not_change_the_text_hash() -> None:
    (plain,) = chunk([paragraph("Backups run nightly.")])
    (hyphenated,) = chunk([paragraph("Back\u00adups run night\u00adly.")])

    assert hyphenated.text == "Back\u00adups run night\u00adly."
    assert hyphenated.text_hash == plain.text_hash


def test_the_text_hash_normalises_as_the_catalogue_does() -> None:
    text = "Sauvegarde\u00a0 régu\u00adlière.\n"

    (passage,) = chunk([paragraph(text)])

    assert passage.text_hash == hashlib.sha256(normalise(text).encode()).hexdigest()


# --- Whole-input properties -----------------------------------------------------------------


def random_document(seed: int) -> list[ParsedBlock]:
    """Headings three deep, body blocks of every kind and length, across pages, from a seed."""
    rng = random.Random(seed)  # noqa: S311 -- reproducible test data, not a secret
    blocks: list[ParsedBlock] = []
    path: tuple[str, ...] = ()
    page = 1
    for _ in range(rng.randint(5, 60)):
        page += rng.random() < 0.2
        if rng.random() < 0.15:
            path = (*path[: rng.randint(0, min(len(path), 2))], words(rng.randint(1, 5)))
            blocks.append(ParsedBlock(path[-1], page, path, BlockKind.HEADING))
            continue
        kind = rng.choice([BlockKind.PARAGRAPH, BlockKind.LIST_ITEM, BlockKind.TABLE_ROW])
        text = sentences(rng.randint(1, 30), rng.randint(1, 40))
        blocks.append(ParsedBlock(text, page, path, kind))
    return blocks


@pytest.mark.parametrize("seed", range(25))
def test_passages_keep_every_word_of_the_input_once_and_in_order(seed: int) -> None:
    blocks = random_document(seed)

    passages = chunk(blocks)

    assert [word for p in passages for word in p.text.split()] == [
        word for block in blocks for word in block.text.split()
    ]


@pytest.mark.parametrize("seed", range(25))
def test_no_passage_mixes_text_of_two_heading_sections(seed: int) -> None:
    blocks = random_document(seed)
    body_words = {
        word: block.heading_path
        for block in blocks
        if block.kind is not BlockKind.HEADING
        for word in block.text.split()
    }

    passages = chunk(blocks)

    for passage in passages:
        assert {body_words.get(word, passage.heading_path) for word in passage.text.split()} == {
            passage.heading_path
        }


def test_no_blocks_give_no_passages() -> None:
    assert chunk([]) == []


def test_a_block_of_whitespace_gives_no_passage() -> None:
    assert chunk([paragraph("  \n\t ")]) == []


# --- Determinism ----------------------------------------------------------------------------

_RUN_IN_FRESH_INTERPRETER = """
import json, sys
from kanon.documents.chunking import chunk
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
blocks = [ParsedBlock(t, p, tuple(h), BlockKind(k)) for t, p, h, k in json.load(sys.stdin)]
print(json.dumps([[d.ordinal, d.text, d.heading_path, d.page_start, d.page_end, d.text_hash]
                  for d in chunk(blocks)]))
"""


def chunk_in_fresh_interpreter(blocks: list[ParsedBlock], hash_seed: str) -> object:
    encoded = json.dumps([[b.text, b.page, b.heading_path, b.kind.value] for b in blocks])
    result = subprocess.run(  # noqa: S603 -- this interpreter, a literal script, no shell
        [sys.executable, "-c", _RUN_IN_FRESH_INTERPRETER],
        input=encoded,
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONHASHSEED": hash_seed, "PYTHONPATH": ":".join(sys.path)},
    )
    return json.loads(result.stdout)


def test_the_same_blocks_give_the_same_passages_across_runs() -> None:
    blocks = random_document(7)
    here = [
        [d.ordinal, d.text, list(d.heading_path), d.page_start, d.page_end, d.text_hash]
        for d in chunk(blocks)
    ]

    assert chunk_in_fresh_interpreter(blocks, "1") == here
    assert chunk_in_fresh_interpreter(blocks, "2") == here


# --- Golden output --------------------------------------------------------------------------


def golden_document() -> list[ParsedBlock]:
    """A fixed document that exercises every rule: headings three deep, packing, a block split
    at sentence ends, a short passage merged into the one before, text across pages, and text
    that `kanon_catalogue.normalise`, which the text hash applies, changes: a soft hyphen, a
    decomposed character and a whitespace run. Its words are its own, so the
    document is the same whatever other tests ran first."""
    rng = random.Random(2026)  # noqa: S311 -- reproducible test data, not a secret
    serial = count()

    def text(sentence_count: int) -> str:
        return " ".join(
            " ".join(f"g{next(serial)}" for _ in range(rng.randint(3, 25))) + "."
            for _ in range(sentence_count)
        )

    policy, scope, restore = ("Policy",), ("Policy", "Scope"), ("Policy", "Scope", "Restore")
    return [
        paragraph(text(3), page=1),
        heading(*policy, page=1),
        paragraph(text(8), *policy, page=1),
        paragraph(text(9), *policy, page=2),
        ParsedBlock(text(2), 2, policy, BlockKind.LIST_ITEM),
        heading(*scope, page=2),
        paragraph(text(40), *scope, page=3),
        heading(*restore, page=3),
        ParsedBlock(text(4), 3, restore, BlockKind.TABLE_ROW),
        ParsedBlock(text(4), 4, restore, BlockKind.TABLE_ROW),
        paragraph(
            "Re\u00adstore drills reach the cafe\u0301 network   and\tend.", *restore, page=4
        ),
        paragraph(text(1), *restore, page=4),
    ]


# The digest of the passages of `golden_document()`, under each CHUNKER_VERSION it has had.
# Recorded again for "2" when the document gained its normalised paragraph; the chunker did not
# change.
GOLDEN_PASSAGES: Final = {"2": "5f8728edacb0dac7d58bcbf6511612a91846fbae262bd599a299f87861e6484e"}


def test_the_golden_document_gives_the_passages_recorded_for_the_chunker_version() -> None:
    mismatch = golden_mismatch(
        passages_digest(chunk(golden_document())),
        GOLDEN_PASSAGES,
        CHUNKER_VERSION,
        "CHUNKER_VERSION in kanon/documents/chunking.py",
    )
    assert mismatch is None, mismatch
