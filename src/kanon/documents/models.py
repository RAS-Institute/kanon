"""Uploaded documents and the passages they are split into.

A document's file is a record of origin; its passages are derived from the file, the parser version
and the chunker version, and can be rebuilt (docs/ARCHITECTURE.md section 4).

The passages cut under one (chunker version, parser version) pair are one *generation*. Reading
a document again under new versions adds a generation and leaves the earlier ones, because
proposals, and through them human review decisions, point at passages: a rebuild of
derived data must not destroy a record of origin. Passages go only with their document.
"""

import uuid
from dataclasses import dataclass

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.accounts.scoping import OrganisationScoped

# The name of the constraint that allows one copy of a content per organisation. Upload reads it
# to tell a concurrent duplicate from any other integrity error.
UNIQUE_CONTENT_CONSTRAINT = "documents_document_unique_content"


class MediaType(models.TextChoices):
    """The file formats Kanon reads (capability K1)."""

    PDF = "application/pdf", "PDF"
    DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DOCX"
    MARKDOWN = "text/markdown", "Markdown"


class DocumentState(models.TextChoices):
    UPLOADED = "uploaded", _("Uploaded")
    PARSING = "parsing", _("Parsing")
    READY = "ready", _("Ready")
    FAILED = "failed", _("Failed")


@dataclass(frozen=True)
class PassageGeneration:
    """The versions of the parser and the chunker that cut a set of a document's passages."""

    chunker_version: str
    parser_version: str


# The states of a document whose reading is queued or running.
_WAITING = (DocumentState.UPLOADED, DocumentState.PARSING)
# Whether a row names a passage generation: both versions or neither (database constraints).
_NO_GENERATION = models.Q(chunker_version="", parser_version="")
_HAS_GENERATION = ~models.Q(chunker_version="") & ~models.Q(parser_version="")


class Document(OrganisationScoped):
    """One uploaded file of an organisation.

    The file lives in `kanon.documents.storage` under `storage_name`, a random name: the name
    the user gave it is kept here only, as `original_filename`, and never becomes part of a
    path. The same content can be uploaded once per organisation (unique on `sha256`).

    `chunker_version` and `parser_version` name its current passage generation, the one its
    pages and its readers show; both are empty while it has none. A document keeps its current
    generation while it is read again, and keeps it when that reading fails.

    Its state changes only through the `mark_*` methods, each of which sets every field the new
    state implies (also database constraints): `failure_reason` says why the latest reading
    failed. A `failed` document has one and no generation: no reading of it ever succeeded. A
    `ready` document has a generation, and a reason only when a later reading failed. An
    `uploaded` or `parsing` document has no reason.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    title = models.CharField(_("title"), max_length=255)
    original_filename = models.CharField(_("original file name"), max_length=255)
    media_type = models.CharField(_("file type"), max_length=100, choices=MediaType.choices)
    size_bytes = models.PositiveBigIntegerField(_("size in bytes"))
    sha256 = models.CharField(max_length=64)
    storage_name = models.CharField(max_length=32, unique=True, editable=False)
    language = models.CharField(  # noqa: DJ001 -- None means not known
        _("language"),
        max_length=35,
        null=True,
        blank=True,
        help_text=_("The document's language, as a code such as “en” or “bg”, when known."),
    )
    state = models.CharField(
        _("state"), max_length=20, choices=DocumentState.choices, default=DocumentState.UPLOADED
    )
    failure_reason = models.TextField(_("why the latest reading failed"), blank=True)
    chunker_version = models.CharField(max_length=20, blank=True)
    parser_version = models.CharField(max_length=20, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("organisation", "sha256"), name=UNIQUE_CONTENT_CONSTRAINT
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=DocumentState.values),
                name="documents_document_state_valid",
            ),
            models.CheckConstraint(
                condition=(models.Q(state=DocumentState.FAILED) & ~models.Q(failure_reason=""))
                | models.Q(state=DocumentState.READY)
                | (models.Q(state__in=_WAITING) & models.Q(failure_reason="")),
                name="documents_document_reason_only_after_a_failed_reading",
            ),
            models.CheckConstraint(
                condition=_NO_GENERATION | _HAS_GENERATION,
                name="documents_document_generation_whole",
            ),
            models.CheckConstraint(
                condition=(models.Q(state=DocumentState.READY) & _HAS_GENERATION)
                | (models.Q(state=DocumentState.FAILED) & _NO_GENERATION)
                | models.Q(state__in=_WAITING),
                name="documents_document_generation_matches_state",
            ),
            models.CheckConstraint(
                condition=models.Q(media_type__in=MediaType.values),
                name="documents_document_media_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="documents_document_sha256_hex",
            ),
            models.CheckConstraint(
                condition=models.Q(storage_name__regex=r"^[0-9a-f]{32}$"),
                name="documents_document_storage_name_hex",
            ),
        )

    def __str__(self) -> str:
        return self.title

    @property
    def in_progress(self) -> bool:
        """Whether the document waits for its reading or is being read."""
        return self.state in _WAITING

    @property
    def has_failed(self) -> bool:
        return self.state == DocumentState.FAILED

    @property
    def latest_reading_failed(self) -> bool:
        """Whether its latest reading failed, leaving it `failed` or on an earlier generation."""
        return self.failure_reason != ""

    @property
    def generation(self) -> PassageGeneration | None:
        """Its current passage generation; None until a reading has succeeded."""
        if not self.chunker_version:
            return None
        return PassageGeneration(self.chunker_version, self.parser_version)

    def mark_uploaded(self) -> None:
        """Waiting to be read (again). Its current generation stays current until replaced."""
        self._enter(DocumentState.UPLOADED, self.generation)

    def mark_parsing(self) -> None:
        self._enter(DocumentState.PARSING, self.generation)

    def mark_ready(self, generation: PassageGeneration) -> None:
        """Read, with `generation` as its current passages."""
        self._enter(DocumentState.READY, generation)

    def mark_failed(self, reason: str) -> None:
        """Its reading failed, and it has no generation to fall back on."""
        self._enter(DocumentState.FAILED, None, reason)

    def mark_reading_failed_on(self, generation: PassageGeneration, reason: str) -> None:
        """A reading again failed: `ready` still, on `generation`, the one it had."""
        self._enter(DocumentState.READY, generation, reason)

    def _enter(
        self, state: DocumentState, generation: PassageGeneration | None, failure_reason: str = ""
    ) -> None:
        self.state = state
        self.failure_reason = failure_reason
        self.chunker_version = generation.chunker_version if generation else ""
        self.parser_version = generation.parser_version if generation else ""
        self.save(update_fields=["state", "failure_reason", "chunker_version", "parser_version"])


class Passage(OrganisationScoped):
    """A span of a document's text, the unit that is embedded, proposed and reviewed.

    `locator` says where the passage is for a person: `page_start`, `page_end` and `heading_path`.
    `chunker_version` and `parser_version` name the generation it belongs to; `ordinal` counts
    within that generation. A passage is never edited, and is deleted only with its document
    (docs/ARCHITECTURE.md section 10).
    """

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="passages")
    chunker_version = models.CharField(max_length=20)
    parser_version = models.CharField(max_length=20)
    ordinal = models.PositiveIntegerField()
    text = models.TextField()
    locator = models.JSONField(default=dict)
    char_start = models.PositiveIntegerField()
    char_end = models.PositiveIntegerField()
    text_hash = models.CharField(max_length=64)

    class Meta:
        ordering = ("document_id", "chunker_version", "parser_version", "ordinal")
        constraints = (
            models.UniqueConstraint(
                fields=("document", "chunker_version", "parser_version", "ordinal"),
                name="documents_passage_unique_ordinal_in_generation",
            ),
            models.CheckConstraint(
                condition=_HAS_GENERATION, name="documents_passage_has_generation"
            ),
            models.CheckConstraint(
                condition=models.Q(char_end__gte=models.F("char_start")),
                name="documents_passage_span_ordered",
            ),
        )

    def __str__(self) -> str:
        return f"{self.document_id}#{self.ordinal}"
