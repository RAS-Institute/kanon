"""The files of a catalogue bundle, one pydantic model per file kind.

Every model refuses keys it does not know: a misspelt field is an error, never silently
ignored text. Models are frozen; a bundle is read, checked and hashed, never edited.
"""

import re
from datetime import date
from enum import StrEnum
from typing import Annotated, ClassVar, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

# PostgreSQL text and jsonb cannot hold U+0000, so a bundle that does could not be imported. A YAML
# file can spell it as an escape or in base64, so each text is checked as read.
NUL = "\x00"
NUL_REFUSED = "the text contains a null character (U+0000), which cannot be stored"

_KEY = re.compile(r"[a-z0-9]+(?:[a-z0-9._:-]*[a-z0-9])?")


def _check_key(value: str) -> str:
    if _KEY.fullmatch(value) is None:
        msg = (
            "a key is lowercase letters and digits, with '.', '_', ':' or '-' between them, "
            f"not {value!r}"
        )
        raise ValueError(msg)
    return value


def _check_storable(value: str) -> str:
    if NUL in value:
        raise ValueError(NUL_REFUSED)
    return value


def _check_not_empty[T](items: tuple[T, ...]) -> tuple[T, ...]:
    # Checked after the items, not as a length constraint on the field: pydantic reports a
    # length constraint as broken whenever an item fails, which would add a false problem.
    if not items:
        msg = "at least one item is required"
        raise ValueError(msg)
    return items


Key = Annotated[str, AfterValidator(_check_key)]
# Every text field of a file model has one of the types below. The patterned ones admit no
# U+0000; the free ones check for it.
NonEmpty = Annotated[str, Field(min_length=1), AfterValidator(_check_storable)]
Language = Annotated[str, Field(pattern=r"^[a-z]{2}$")]
MemberState = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Url = Annotated[str, Field(pattern=r"^https?://\S+$"), AfterValidator(_check_storable)]


class Applicability(StrEnum):
    AS_PUBLISHED = "as_published"
    INDICATIVE = "indicative"


class Relation(StrEnum):
    IMPLEMENTS = "implements"
    IMPLEMENTS_PARTIALLY = "implements_partially"
    GOES_BEYOND = "goes_beyond"
    NONE_FOUND = "none_found"


class SummaryOrigin(StrEnum):
    MACHINE = "machine"
    HUMAN = "human"


class CatalogueModel(BaseModel):
    """Base of every file model: unknown keys are errors, and nothing is edited after reading."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Fields holding records of their own, which hash and validate separately: a change to an
    # evidence example must not invalidate the sign-off on its requirement's text.
    nested_records: ClassVar[frozenset[str]] = frozenset()


class CatalogueFile(CatalogueModel):
    """`catalogue.yaml`: what the bundle is a catalogue of.

    `applicability_note` is free English text saying which entity types the evidence examples
    marked `as_published` apply to. It is not quoted from a source, so the
    quotation check does not read it, and it is never embedded. Every field is stored with the
    catalogue version and covered by its bundle hash.
    """

    framework: Key
    title: NonEmpty
    version: NonEmpty
    base_act: NonEmpty
    applicability_note: NonEmpty | None = None


class Source(CatalogueModel):
    """`sources/<key>.yaml`: one fetched source document. Its text is `snapshots/<key>.txt`."""

    key: Key
    kind: NonEmpty
    title: NonEmpty
    identifier: NonEmpty
    url: Url
    language: Language
    fetched_at: date
    snapshot_sha256: Sha256
    licence: NonEmpty


class Quotation(CatalogueModel):
    """Text quoted exactly from a source; the validator checks it against the snapshot."""

    language: Language
    verbatim: NonEmpty
    source: Key
    source_locator: NonEmpty


class EvidenceExample(CatalogueModel):
    key: Key
    text: Quotation
    guidance_section: NonEmpty
    applicability: Applicability


class Requirement(CatalogueModel):
    """`requirements/<name>.yaml`: one requirement and the evidence examples attached to it."""

    nested_records: ClassVar[frozenset[str]] = frozenset({"evidence_examples"})

    key: Key
    locator: dict[NonEmpty, NonEmpty]
    title: NonEmpty
    text: Quotation
    evidence_examples: tuple[EvidenceExample, ...] = ()


class Summary(CatalogueModel):
    """A short description of a provision. Not legal text, and never used for matching."""

    language: Language
    text: NonEmpty
    origin: SummaryOrigin


class NationalProvision(CatalogueModel):
    key: Key
    relation: Relation
    locator: NonEmpty | None = None
    text: Quotation | None = None
    summary: Summary | None = None
    note: NonEmpty | None = None

    @model_validator(mode="after")
    def _text_matches_relation(self) -> Self:
        if self.relation is Relation.NONE_FOUND:
            return self._check_none_found()
        if self.text is None or self.locator is None:
            msg = f"relation {self.relation} requires the provision's locator and text"
            raise ValueError(msg)
        return self

    def _check_none_found(self) -> Self:
        if self.text is not None:
            msg = "relation none_found requires empty text"
            raise ValueError(msg)
        if self.note is None:
            msg = "relation none_found requires a note saying where the search was made"
            raise ValueError(msg)
        return self


class ProvisionsFile(CatalogueModel):
    """`national/<ms>/provisions/<name>.yaml`: the provisions implementing one requirement."""

    requirement: Key
    member_state: MemberState
    provisions: Annotated[tuple[NationalProvision, ...], AfterValidator(_check_not_empty)]


class LayerFile(CatalogueModel):
    """`national/<ms>/layer.yaml`: one Member State's layer and the source acts it draws on."""

    member_state: MemberState
    version: NonEmpty
    acts: Annotated[tuple[Key, ...], AfterValidator(_check_not_empty)]
