"""The JSON file a gold set is exported to and imported from.

It names nothing by a database id: a document by the SHA-256 of its file, a requirement by its
key in a catalogue version, a passage by its document and the hash of its text. So the labels
find their passages again after the documents were deleted and uploaded anew, or in another
Kanon, as long as the same chunker version cuts them.

It names no person either: a labeller is a position in the list. An imported file is untrusted
input: `read` bounds its size and refuses whatever the schema does not state. It also bounds the
errors collected about it: pydantic holds one for each wrong entry and each unknown key, and a
file of the largest size may hold more than a million. So every list stops at its first wrong
entry (`FailFast`), and every object keeps one unknown key.
"""

from typing import Annotated, Final, Literal

from django.core.files.uploadedfile import UploadedFile
from pydantic import BaseModel, ConfigDict, FailFast, Field, ValidationError, model_validator

from kanon.evaluation.errors import GoldSetFileError, GoldSetFileTooLargeError
from kanon_catalogue.schema import Sha256

FORMAT: Final = "kanon-gold-set-1"
# A label takes about 250 bytes, so this holds some 20,000.
MAX_BYTES: Final = 5 * 1024 * 1024

Name = Annotated[str, Field(min_length=1, max_length=200)]


class FileModel(BaseModel):
    """Base of every part: an unknown key or a value of another type is an error."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def _keep_one_unknown_key(cls, content: object) -> object:
        """Drop every unknown key but the first, which is enough to refuse the file."""
        if not isinstance(content, dict):
            return content
        first = next((key for key in content if key not in cls.model_fields), None)
        return {
            key: value for key, value in content.items() if key in cls.model_fields or key == first
        }


class FileCatalogue(FileModel):
    """The catalogue version whose requirements were labelled."""

    framework: Name
    version: Name
    bundle_hash: Sha256


class FileReading(FileModel):
    """The labeller has read the document (its file's SHA-256) for the requirement (its key)."""

    requirement: Name
    document: Sha256


class PassageReference(FileModel):
    """A passage, by its document and the hash of its text. `occurrence` counts, from 1 in reading
    order, the passages of the document with that same text: a repeated paragraph is several
    passages, and a labeller may have marked only one."""

    document: Sha256
    text_hash: Sha256
    occurrence: Annotated[int, Field(ge=1)]


class FileLabel(PassageReference):
    """The labeller marked the passage as evidence for the requirement (its key)."""

    requirement: Name

    @property
    def passage(self) -> PassageReference:
        return PassageReference(
            document=self.document, text_hash=self.text_hash, occurrence=self.occurrence
        )


class FileLabeller(FileModel):
    """What one person marked. Who it was is not in the file."""

    readings: Annotated[list[FileReading], FailFast()]
    labels: Annotated[list[FileLabel], FailFast()]


class GoldSetFile(FileModel):
    format: Literal["kanon-gold-set-1"]
    catalogue: FileCatalogue
    documents: Annotated[list[Sha256], FailFast(), Field(min_length=1)]
    labellers: Annotated[list[FileLabeller], FailFast(), Field(min_length=1)]


def read(file: UploadedFile) -> GoldSetFile:
    """The uploaded file's content, or `GoldSetFileError` saying where it departs from the
    format: of each list, its first wrong entry only."""
    if (file.size or 0) > MAX_BYTES:
        raise GoldSetFileTooLargeError(MAX_BYTES)
    try:
        return GoldSetFile.model_validate_json(file.read())
    except ValidationError as error:
        raise GoldSetFileError(
            [
                _problem(each["loc"], each["msg"])
                for each in error.errors(
                    include_url=False, include_context=False, include_input=False
                )
            ]
        ) from error


def _problem(location: tuple[int | str, ...], message: str) -> str:
    place = ".".join(str(part) for part in location)
    return f"{place}: {message}" if place else message


def write(content: GoldSetFile) -> bytes:
    return f"{content.model_dump_json(indent=1)}\n".encode()
