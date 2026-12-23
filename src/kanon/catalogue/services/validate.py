"""Sign off a catalogue record: a validator accepts or rejects the exact text they read.

A decision is bound to the record's content hash and to its source's content hash, so it applies to
that text read against that source only: a re-import that changes either leaves the decision in the
table as history and the record unvalidated again. Decisions are events (docs/ARCHITECTURE.md
section 4): a new decision supersedes the previous one, which is never changed.
"""

from dataclasses import dataclass

from django.db import transaction

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.errors import (
    NoteRequiredError,
    OwnUploadError,
    RecordChangedError,
    ValidatorRequiredError,
)
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalLayerVersion,
    ValidationDecision,
    Verdict,
)
from kanon.catalogue.permissions import is_catalogue_validator
from kanon.catalogue.selectors import ValidatedRecord, source_hash, uploader_ids


@dataclass(frozen=True)
class Reading:
    """What the validator read: the content hashes of the record and of its source, as the page
    showed them (`source_hash` empty for a record that quotes nothing)."""

    content_hash: str
    source_hash: str


def reading_of(record: ValidatedRecord) -> Reading:
    """The hashes a page showing `record` now carries into the decision form."""
    return Reading(record.content_hash, source_hash(record))


def may_decide(user: User, record: ValidatedRecord) -> bool:
    """Whether `decide` would let the user sign off this record: a staff validator who did not
    upload any import of the record's version. A person does not sign off their own upload
    (docs/ARCHITECTURE.md section 10)."""
    return is_catalogue_validator(user) and user.pk not in uploader_ids(record.owning_version())


def decide(
    record: ValidatedRecord, verdict: Verdict, note: str, validator: User, read: Reading
) -> ValidationDecision:
    """Record the validator's verdict on the record as they read it (`read`), with an audit event.

    The record's version is locked, which an import of the same version waits for, and the
    stored record and its source must still have the hashes in `read`; otherwise the text
    changed under the validator (`RecordChangedError`). Anyone who uploaded the version is
    refused (`OwnUploadError`). A rejection needs a note saying why (`NoteRequiredError`).
    """
    if not is_catalogue_validator(validator):
        raise ValidatorRequiredError
    note = note.strip()
    if verdict == Verdict.REJECTED and not note:
        raise NoteRequiredError
    with transaction.atomic():
        version = _locked(record.owning_version())
        if validator.pk in uploader_ids(version):
            raise OwnUploadError(str(version))
        if _stored_reading(record) != read:
            raise RecordChangedError(record.key)
        decision = ValidationDecision.objects.create(
            record_type=record.record_type,
            record_id=record.pk,
            content_hash=read.content_hash,
            source_hash=read.source_hash,
            verdict=verdict,
            note=note,
            validator=validator,
        )
        data = {
            "record_type": record.record_type,
            "key": record.key,
            "content_hash": read.content_hash,
            "source_hash": read.source_hash,
            "verdict": verdict,
        }
        audit.record(validator, actions.VALIDATION_DECISION_RECORDED, decision, data, None)
    return decision


def _stored_reading(record: ValidatedRecord) -> Reading | None:
    """The record's hashes as stored now, read under the version lock; None if it is gone."""
    stored = (
        type(record)
        .objects.filter(pk=record.pk)
        .values_list("content_hash", "source__content_hash")
        .first()
    )
    if stored is None:
        return None
    content_hash, stored_source_hash = stored
    return Reading(content_hash, stored_source_hash or "")


def _locked(
    version: CatalogueVersion | NationalLayerVersion,
) -> CatalogueVersion | NationalLayerVersion:
    return type(version).objects.select_for_update().get(pk=version.pk)
