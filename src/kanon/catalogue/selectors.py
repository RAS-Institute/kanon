"""Read queries over the catalogue: which versions a user may see, a record's validation
state and a version's counts, the records a validator walks through, and the context of a
quotation in its source."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from django.db.models import Prefetch, QuerySet

from kanon.accounts.models import User
from kanon.accounts.permissions import is_active_staff
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    RecordType,
    Requirement,
    ValidationDecision,
    ValidationState,
    VersionState,
    VersionUpload,
)
from kanon_catalogue.normalise import normalise

type ValidatedRecord = Requirement | EvidenceExample | NationalProvision


@dataclass(frozen=True)
class VersionSummary:
    """How many of a version's records are in each validation state."""

    unvalidated: int
    accepted: int
    rejected: int


@dataclass(frozen=True)
class RecordValidation:
    """A record, its validation state, and the decision that gives it (None if unvalidated)."""

    record: ValidatedRecord
    state: ValidationState
    decision: ValidationDecision | None


def visible_versions(user: User) -> QuerySet[CatalogueVersion]:
    """The catalogue versions the user may read. Drafts and withdrawn versions are for staff,
    who upload and validate them; everyone else reads published versions only, as an
    organisation's catalogue browser does."""
    if is_active_staff(user):
        return CatalogueVersion.objects.all()
    return published_versions()


def visible_layers(version: CatalogueVersion, user: User) -> QuerySet[NationalLayerVersion]:
    """The national layer versions on `version` the user may read; same rule as
    `visible_versions`."""
    if is_active_staff(user):
        return NationalLayerVersion.objects.filter(catalogue_version=version)
    return published_layers(version)


def published_versions() -> QuerySet[CatalogueVersion]:
    """The catalogue versions the catalogue browser shows, to every user, staff included."""
    return CatalogueVersion.objects.filter(state=VersionState.PUBLISHED)


def published_layers(version: CatalogueVersion) -> QuerySet[NationalLayerVersion]:
    return NationalLayerVersion.objects.filter(
        catalogue_version=version, state=VersionState.PUBLISHED
    )


def layers_replaced_by(
    version: CatalogueVersion | NationalLayerVersion,
) -> QuerySet[NationalLayerVersion]:
    """The published layer that publishing `version` withdraws: for a layer, the one of its
    Member State published on its catalogue version (the index `catalogue_layer_one_published`
    keeps it to one); for a catalogue version, none. The page that names it and the service
    that withdraws it both ask here."""
    if not isinstance(version, NationalLayerVersion):
        return NationalLayerVersion.objects.none()
    return published_layers(version.catalogue_version).filter(member_state=version.member_state)


def source_hash(record: ValidatedRecord) -> str:
    """The content hash of the source the record quotes; empty when it quotes nothing."""
    return "" if record.source is None else record.source.content_hash


def uploader_ids(version: CatalogueVersion | NationalLayerVersion) -> set[int]:
    """Everyone who uploaded the version, by user id: each upload that created or replaced it.

    A national layer is known by its framework, Member State and version, so an upload counts
    even if the layer was since removed and pushed again.
    `uploaded_by` is among them in any case; it is added so that the rule holds for a version
    whose uploads were never recorded, which no import leaves.
    """
    if isinstance(version, NationalLayerVersion):
        uploads = VersionUpload.objects.filter(
            layer_framework=version.catalogue_version.framework,
            layer_member_state=version.member_state,
            layer_label=version.version,
        )
    else:
        uploads = VersionUpload.objects.filter(catalogue_version=version)
    return {version.uploaded_by_id, *uploads.values_list("uploaded_by_id", flat=True)}


def validation_state(record: ValidatedRecord) -> ValidationState:
    """The record's state, by the one rule of `latest_decisions`."""
    return latest_decisions([record])[0].state


def latest_decisions(records: Iterable[ValidatedRecord]) -> list[RecordValidation]:
    """Each record with its validation state and the decision behind it, in the order given,
    with one query per record type.

    A record's state is the verdict of its latest decision bound to both its current content
    hash and its source's current content hash, else `unvalidated`. A decision on earlier text
    of the record, or on the record as it stood against an earlier form of its
    source, no longer applies.
    """
    records = list(records)
    latest: dict[tuple[str, int, str, str], ValidationDecision] = {}
    for record_type in {record.record_type for record in records}:
        ids = [record.pk for record in records if record.record_type == record_type]
        decisions = ValidationDecision.objects.filter(record_type=record_type, record_id__in=ids)
        # Ascending ids: each later decision overwrites an earlier one on the same text.
        for decision in decisions.select_related("validator").order_by("id"):
            key = (record_type, decision.record_id, decision.content_hash, decision.source_hash)
            latest[key] = decision
    return [
        _record_validation(
            record,
            latest.get((record.record_type, record.pk, record.content_hash, source_hash(record))),
        )
        for record in records
    ]


def _record_validation(
    record: ValidatedRecord, decision: ValidationDecision | None
) -> RecordValidation:
    if decision is None:
        return RecordValidation(record, ValidationState.UNVALIDATED, None)
    return RecordValidation(record, ValidationState(decision.verdict), decision)


def version_summary(version: CatalogueVersion | NationalLayerVersion) -> VersionSummary:
    return summary_of(latest_decisions(validated_records(version)))


def summary_of(validations: Iterable[RecordValidation]) -> VersionSummary:
    """How many of the records are in each validation state."""
    counts = Counter(validation.state for validation in validations)
    return VersionSummary(
        unvalidated=counts[ValidationState.UNVALIDATED],
        accepted=counts[ValidationState.ACCEPTED],
        rejected=counts[ValidationState.REJECTED],
    )


def validated_records(version: CatalogueVersion | NationalLayerVersion) -> list[ValidatedRecord]:
    """The records of a version that validators sign off, in the order a validator reads them:
    each requirement followed by its evidence examples; a layer's provisions in requirement
    order. Every order is by positions the bundle hash covers. Sources are not among them:
    what is signed off is each quotation, read with its source."""
    if isinstance(version, NationalLayerVersion):
        return list(_provisions(version))
    return list(_catalogue_records(version))


def records_of_catalogue(
    version: CatalogueVersion, layers: Iterable[NationalLayerVersion]
) -> list[RecordValidation]:
    """The records of a catalogue version and of the given national layers on it, each with its
    validation state, in reading order (`validated_records`), the layers by Member State."""
    ordered = sorted(layers, key=lambda layer: (layer.member_state, layer.pk))
    return latest_decisions(
        [
            *validated_records(version),
            *(record for layer in ordered for record in validated_records(layer)),
        ]
    )


def _catalogue_records(version: CatalogueVersion) -> Iterator[ValidatedRecord]:
    examples = EvidenceExample.objects.select_related("source", "requirement")
    requirements = Requirement.objects.filter(catalogue_version=version).select_related("source")
    for requirement in requirements.prefetch_related(Prefetch("evidence_examples", examples)):
        yield requirement
        yield from requirement.evidence_examples.all()


def _provisions(layer: NationalLayerVersion) -> QuerySet[NationalProvision]:
    return (
        NationalProvision.objects.filter(layer_version=layer)
        .select_related("layer_version", "requirement", "source")
        .order_by("requirement__position", "position", "id")
    )


@dataclass(frozen=True)
class RecordFilter:
    """What a validator narrows a version's records to; None lets every value through."""

    state: ValidationState | None = None
    record_type: RecordType | None = None
    member_state: str | None = None

    def admits(self, validation: RecordValidation) -> bool:
        record = validation.record
        return (
            self.state in (None, validation.state)
            and self.record_type in (None, record.record_type)
            and self.member_state in (None, member_state_of(record))
        )


def member_state_of(record: ValidatedRecord) -> str | None:
    """The Member State of a national provision; None for a record of the EU catalogue."""
    if isinstance(record, NationalProvision):
        return record.layer_version.member_state
    return None


def next_unvalidated(
    validations: list[RecordValidation], after: ValidatedRecord | None
) -> ValidatedRecord | None:
    """The first unvalidated record after `after` in reading order, wrapping round to the start;
    None when no other record is unvalidated. `after` None means from the start."""
    position = next(
        (
            index
            for index, validation in enumerate(validations)
            if after is not None and _same_record(validation.record, after)
        ),
        -1,
    )
    following = validations[position + 1 :] + validations[: max(position, 0)]
    return next(
        (
            validation.record
            for validation in following
            if validation.state is ValidationState.UNVALIDATED
        ),
        None,
    )


def _same_record(first: ValidatedRecord, second: ValidatedRecord) -> bool:
    return (first.record_type, first.pk) == (second.record_type, second.pk)


def decision_history(record: ValidatedRecord) -> QuerySet[ValidationDecision]:
    """Every decision on the record, oldest first, those on earlier text of it included."""
    return ValidationDecision.objects.filter(
        record_type=record.record_type, record_id=record.pk
    ).select_related("validator")


EXCERPT_CONTEXT = 300


@dataclass(frozen=True)
class Excerpt:
    """A quotation in its source: up to `EXCERPT_CONTEXT` characters on each side of it.

    The text is the snapshot normalised as the quotation check reads it (whitespace runs
    collapsed, soft hyphens removed), which is how the quotation was found there.
    """

    before: str
    quotation: str
    after: str
    cut_before: bool
    cut_after: bool


def quotation_excerpt(record: ValidatedRecord) -> Excerpt | None:
    """The record's quotation in the context of its source's snapshot, at its first occurrence.

    None when the record quotes nothing (a provision with relation `none_found`), when its
    source has no stored snapshot, or when the quotation is not in it, which the import's
    quotation check rules out.
    """
    source = record.source
    if source is None or not source.snapshot_text:
        return None
    snapshot = normalise(source.snapshot_text)
    quotation = normalise(record.text)
    start = snapshot.find(quotation)
    if not quotation or start < 0:
        return None
    end = start + len(quotation)
    return Excerpt(
        before=snapshot[max(start - EXCERPT_CONTEXT, 0) : start],
        quotation=quotation,
        after=snapshot[end : end + EXCERPT_CONTEXT],
        cut_before=start > EXCERPT_CONTEXT,
        cut_after=end + EXCERPT_CONTEXT < len(snapshot),
    )


def requirements_of(version: CatalogueVersion) -> QuerySet[Requirement]:
    return Requirement.objects.filter(catalogue_version=version).select_related(
        "source", "catalogue_version"
    )


def evidence_examples_of(version: CatalogueVersion) -> QuerySet[EvidenceExample]:
    return EvidenceExample.objects.filter(requirement__catalogue_version=version).select_related(
        "source", "requirement__catalogue_version"
    )


def provisions_of(layer: NationalLayerVersion) -> QuerySet[NationalProvision]:
    return NationalProvision.objects.filter(layer_version=layer).select_related(
        "source", "layer_version", "requirement__source"
    )
