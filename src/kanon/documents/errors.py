"""Errors raised when a document is refused, stored, found or deleted.

Most messages are shown to the person who uploaded the file, so they are translated and say what to
do next. Three are not, and are plain English for an operator or a developer:
`InvalidStorageNameError`, `DocumentNotFoundError` and `PassageSpanError` report a defect or a
misdirected job; a person sees at most `services.ingest.internal_failure_reason()` in their place.
None of them is ever logged with the file's name (docs/ARCHITECTURE.md section 8).
"""

from collections.abc import Collection

from django.template.defaultfilters import filesizeformat
from django.utils.translation import gettext as _


class DocumentsError(Exception):
    """Base class: a document operation was refused."""


class UnsupportedFileTypeError(DocumentsError):
    """The file's extension is not one Kanon reads."""

    def __init__(self, extension: str, accepted: Collection[str]) -> None:
        super().__init__(
            _("Files of type “%(extension)s” cannot be uploaded. Accepted types: %(accepted)s.")
            % {"extension": extension or _("no extension"), "accepted": ", ".join(accepted)}
        )


class ContentMismatchError(DocumentsError):
    """The file's content is not what its extension claims."""

    def __init__(self, expected: str) -> None:
        super().__init__(
            _(
                "The file's content is not a %(expected)s file, although its name says so. "
                "Save it again from the program that made it and upload that copy."
            )
            % {"expected": expected}
        )


class FileTooLargeError(DocumentsError):
    """The file is larger than the configured limit."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(
            _("The file is larger than the limit of %(limit)s.")
            % {"limit": filesizeformat(limit_bytes)}
        )


class DocumentLimitReachedError(DocumentsError):
    """The organisation already holds as many documents as it may."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            _(
                "This organisation already holds %(limit)d documents, the most it may. "
                "Delete one before uploading another."
            )
            % {"limit": limit}
        )


class DuplicateDocumentError(DocumentsError):
    """The organisation already holds a document with the same content."""

    def __init__(self, existing_title: str) -> None:
        super().__init__(
            _("This file has already been uploaded as “%(title)s”.") % {"title": existing_title}
        )
        self.existing_title = existing_title


class StoredFileMissingError(DocumentsError):
    """A document's file is not in storage, although its row exists."""

    def __init__(self) -> None:
        super().__init__(_("The stored file of this document is missing."))


class InvalidStorageNameError(DocumentsError):
    """A stored name is not one `storage.store` produces; it is refused before it reaches a path."""

    def __init__(self, storage_name: str) -> None:
        super().__init__(f"Not a storage name: {storage_name!r}.")


class DocumentParseError(DocumentsError):
    """A stored document could not be turned into text blocks. Retrying will not help: the
    file itself is the reason, so ingestion records the message and stops."""


class NoParserError(DocumentParseError):
    """No parser is registered for the document's media type."""

    def __init__(self, media_type: str) -> None:
        super().__init__(
            _("Kanon has no reader for files of type “%(media_type)s”.")
            % {"media_type": media_type}
        )


class UnreadableDocumentError(DocumentParseError):
    """The file is damaged or not the format it claims, beyond what upload sniffing sees."""

    def __init__(self, format_label: str) -> None:
        super().__init__(
            _(
                "The file could not be read as a %(format)s document; it may be damaged. "
                "Save it again from the program that made it and upload that copy."
            )
            % {"format": format_label}
        )


class EncryptedDocumentError(DocumentParseError):
    """The PDF is encrypted, so its text cannot be read."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "The PDF is protected with a password or encryption. Save a copy without "
                "the protection and upload that copy."
            )
        )


class NoTextLayerError(DocumentParseError):
    """The PDF has too little text to be anything but scanned images."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "The PDF has no text layer: its pages appear to be scanned images, and Kanon "
                "does not read text from images. Upload a PDF exported from the program that "
                "made the document, or the DOCX file itself."
            )
        )


class EmptyDocumentError(DocumentParseError):
    """The file was read, and holds no text to match against requirements."""

    def __init__(self) -> None:
        super().__init__(
            _("No text was found in the document. Check that the right file was uploaded.")
        )


class TooManyPagesError(DocumentParseError):
    """The PDF has more pages than a document may have."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            _(
                "The PDF has more than %(limit)d pages, the most Kanon reads. "
                "Split it and upload the parts."
            )
            % {"limit": limit}
        )


class ArchiveTooLargeError(DocumentParseError):
    """A DOCX would expand to more than the limit; it is refused before anything is extracted."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(
            _(
                "The DOCX file would expand to more than %(limit)s when opened, the most Kanon "
                "reads. Split it, or remove large embedded images, and upload it again."
            )
            % {"limit": filesizeformat(limit_bytes)}
        )


class TooManyBlocksError(DocumentParseError):
    """The document holds more paragraphs, list items and table rows than Kanon reads."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            _(
                "The document has more than %(limit)d paragraphs, list items and table rows, "
                "the most Kanon reads. Split it and upload the parts."
            )
            % {"limit": limit}
        )


class UnstorableCharacterError(DocumentParseError):
    """The text read from the file holds a null character (U+0000), which cannot be stored."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "The text read from the file contains a null character, which usually comes "
                "from a damaged text layer or a faulty export, and Kanon cannot store it. "
                "Export the document again from the program that made it, or save it as DOCX, "
                "and upload that copy."
            )
        )


class ParseMemoryLimitError(DocumentParseError):
    """Reading the file needed more memory than the parsing process may use; it was stopped."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(
            _(
                "Reading the file needed more than %(limit)s of memory, the most Kanon allows, "
                "and was stopped. Split the document into smaller files and upload those."
            )
            % {"limit": filesizeformat(limit_bytes)}
        )


class ParseTimeoutError(DocumentParseError):
    """Reading the file took longer than ingestion allows; the reader was stopped."""

    def __init__(self, timeout_seconds: float) -> None:
        super().__init__(
            _(
                "Reading the file took longer than %(seconds)d seconds, the most Kanon allows, "
                "and was stopped. Split the document into smaller files and upload those."
            )
            % {"seconds": timeout_seconds}
        )


class ParserStoppedError(DocumentParseError):
    """The process reading the file ended without returning its text."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "The reader stopped before it finished the file, which may be damaged. Save it "
                "again from the program that made it and upload that copy."
            )
        )


class StoredFileAlteredError(DocumentsError):
    """A document's stored file no longer has the SHA-256 it was uploaded with."""

    def __init__(self) -> None:
        super().__init__(
            _(
                "The stored file of this document no longer matches the file that was "
                "uploaded, so Kanon will not use it. Delete the document and upload the file "
                "again."
            )
        )


class DocumentNotFoundError(DocumentsError):
    """No document with this identifier belongs to the organisation named."""

    def __init__(self, document_id: int, organisation_id: int) -> None:
        super().__init__(
            f"Document {document_id} is not a document of organisation {organisation_id}."
        )


class NotRetryableError(DocumentsError):
    """Ingestion can be started again only for a document whose ingestion failed or stopped."""

    def __init__(self) -> None:
        super().__init__(
            _("Only a document whose reading failed or stopped unfinished can be read again.")
        )


class PassageSpanError(DocumentsError):
    """A passage's words are not where the chunker's contract puts them in the full text.

    A defect in Kanon, not in the file: the chunker lost, repeated or reordered a word.
    """

    def __init__(self, ordinal: int) -> None:
        super().__init__(f"Passage {ordinal} does not continue the document's text in order.")
