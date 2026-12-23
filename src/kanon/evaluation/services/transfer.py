"""Export of a gold set as JSON and its import.

Only a frozen set is exported, because the file shows every labeller's labels and no labeller
may see another's while labelling. An import makes a new, open set, which is frozen under the
same rule as any other.

The file names no person, so it can be shared, and a labeller in it may have no account here.
The person importing therefore says whose labels they are: one member who may label for each
labeller in the file, in its order. Rejected: giving them all to the person importing, which would
make two people's labels one person's and lose their agreement. Because nobody named confirms the
labels, only an owner may import, and the set keeps who did.

An import stores everything the file holds or nothing: a label or mark that matches no
requirement, document or passage here refuses the file, and each such problem is reported.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.utils.translation import gettext as _

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability, Role, role_has_capability
from kanon.accounts.selectors import membership_in
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.models import CatalogueVersion, Requirement
from kanon.catalogue.selectors import published_versions, requirements_of
from kanon.documents.models import Document, Passage
from kanon.documents.selectors import passages_of_document
from kanon.evaluation import gold_set_file
from kanon.evaluation.errors import GoldSetFileError, GoldSetNotFrozenError, NoDocumentLeftError
from kanon.evaluation.gold_set_file import (
    FORMAT,
    FileCatalogue,
    FileLabel,
    FileLabeller,
    FileReading,
    GoldSetFile,
    PassageReference,
)
from kanon.evaluation.models import GoldLabel, GoldReading, GoldSet
from kanon.evaluation.selectors import (
    documents_to_label,
    gold_documents,
    labellers_of,
    labels_of_labeller,
    passages_to_label,
    readings_of_labeller,
)
from kanon.evaluation.services.access import require_evaluation
from kanon.evaluation.services.create import store_gold_set


def export_gold_set(gold_set: GoldSet, actor: User) -> bytes:
    """The frozen gold set as a file `import_gold_set` reads, labellers in `labellers_of`
    order. Refused with `NoDocumentLeftError` when every document was deleted: the labels went
    with them."""
    require_evaluation(actor, gold_set.organisation, Capability.EXPORT)
    if not gold_set.is_frozen:
        raise GoldSetNotFrozenError
    documents = list(gold_documents(gold_set))
    if not documents:
        raise NoDocumentLeftError
    references = {
        passage_id: reference
        for document in documents
        for reference, passage_id in _references(
            document.document, passages_to_label(document)
        ).items()
    }
    version = gold_set.catalogue_version
    return gold_set_file.write(
        GoldSetFile(
            format=FORMAT,
            catalogue=FileCatalogue(
                framework=version.framework,
                version=version.version,
                bundle_hash=version.bundle_hash,
            ),
            documents=sorted(document.document.sha256 for document in documents),
            labellers=[
                _exported_labeller(gold_set, labeller, references)
                for labeller in labellers_of(gold_set)
            ],
        )
    )


def _exported_labeller(
    gold_set: GoldSet, labeller: User, references: dict[int, PassageReference]
) -> FileLabeller:
    return FileLabeller(
        readings=[
            FileReading(requirement=reading.requirement.key, document=reading.document.sha256)
            for reading in readings_of_labeller(gold_set, labeller)
        ],
        labels=[
            FileLabel(
                requirement=label.requirement.key, **references[label.passage_id].model_dump()
            )
            for label in labels_of_labeller(gold_set, labeller)
        ],
    )


def _references(document: Document, passages: Iterable[Passage]) -> dict[PassageReference, int]:
    """The id of each passage of the document, by the reference a file names it with."""
    seen: Counter[str] = Counter()
    references = {}
    for passage in passages:
        seen[passage.text_hash] += 1
        reference = PassageReference(
            document=document.sha256,
            text_hash=passage.text_hash,
            occurrence=seen[passage.text_hash],
        )
        references[reference] = passage.pk
    return references


def import_gold_set(
    organisation: Organisation,
    actor: User,
    name: str,
    file: UploadedFile,
    labeller_emails: Sequence[str],
) -> GoldSet:
    """Create an open gold set from an exported file, its labels and marks stored as those of
    the members with these email addresses, in the file's order of labellers.

    Refused as a whole with `GoldSetFileError`, which lists every problem, unless the file has
    the format's shape, its catalogue version is published here with the same content, each of
    its documents is ready here, every label and mark matches, and each address is a different
    member's who may label. Only an owner may import. The set keeps who imported it; the audit
    event also names the labellers."""
    require_evaluation(actor, organisation, Capability.IMPORT_GOLD_SET)
    content = gold_set_file.read(file)
    labellers = _named_labellers(organisation, labeller_emails, len(content.labellers))
    with transaction.atomic():
        matched = _match(organisation, content)
        gold_set = store_gold_set(
            GoldSet(
                organisation=organisation,
                name=name,
                catalogue_version=matched.version,
                imported_by=actor,
            ),
            actor,
            list(matched.documents.values()),
        )
        for labeller, marked in zip(labellers, content.labellers, strict=True):
            _store(gold_set, labeller, marked, matched)
        audit.record(
            actor,
            actions.GOLD_SET_IMPORTED,
            gold_set,
            {"labeller_ids": [labeller.pk for labeller in labellers]},
            organisation,
        )
    return gold_set


def _named_labellers(
    organisation: Organisation, emails: Sequence[str], expected: int
) -> list[User]:
    if len(emails) != expected:
        raise GoldSetFileError(
            [
                _(
                    "The file holds the labels of %(expected)d labellers and you named %(named)d. "
                    "Name one member for each, in the file's order."
                )
                % {"expected": expected, "named": len(emails)}
            ]
        )
    found = {email: _labeller(organisation, email) for email in emails}
    problems = [
        _("%(email)s is not a member of this organisation who may label.") % {"email": email}
        for email, user in found.items()
        if user is None
    ]
    if problems:
        raise GoldSetFileError(problems)
    labellers = [user for user in found.values() if user is not None]
    if len({user.pk for user in labellers}) < expected:
        raise GoldSetFileError([_("Name a different member for each labeller in the file.")])
    return labellers


def _labeller(organisation: Organisation, email: str) -> User | None:
    """The active member with this address whose role lets them label; None otherwise."""
    user = User.objects.with_email(email).filter(is_active=True).first()
    membership = None if user is None else membership_in(user, organisation.pk)
    if membership is None or not role_has_capability(Role(membership.role), Capability.DECIDE):
        return None
    return user


@dataclass(frozen=True)
class _Matched:
    """What the file's references stand for here."""

    version: CatalogueVersion
    requirements: dict[str, Requirement]
    documents: dict[str, Document]
    passages: dict[PassageReference, int]


def _match(organisation: Organisation, content: GoldSetFile) -> _Matched:
    """Everything the file refers to, found here; raise `GoldSetFileError` with each reference
    that finds nothing and each entry given twice.

    Locks the documents, which a reading that would replace their current passages waits for, so
    that the set keeps the generation matched here. Call inside `transaction.atomic`."""
    version = _version(content.catalogue)
    ready = documents_to_label(organisation).filter(sha256__in=content.documents)
    documents = {document.sha256: document for document in ready.select_for_update(no_key=True)}
    matched = _Matched(
        version,
        {requirement.key: requirement for requirement in requirements_of(version)},
        documents,
        {
            reference: passage_id
            for document in documents.values()
            for reference, passage_id in _references(
                document, passages_of_document(document)
            ).items()
        },
    )
    problems = [
        *(
            _("No ready document here has the SHA-256 %(sha256)s. Upload that file first.")
            % {"sha256": sha256}
            for sha256 in content.documents
            if sha256 not in documents
        ),
        *_repeated(content),
        *(
            problem
            for number, labeller in enumerate(content.labellers, start=1)
            for problem in _unmatched(number, labeller, matched, set(content.documents))
        ),
    ]
    if problems:
        raise GoldSetFileError(problems)
    return matched


def _version(catalogue: FileCatalogue) -> CatalogueVersion:
    wanted = (catalogue.framework, catalogue.version, catalogue.bundle_hash)
    for version in published_versions():
        if (version.framework, version.version, version.bundle_hash) == wanted:
            return version
    raise GoldSetFileError(
        [
            _(
                "The labels were made on catalogue version %(framework)s %(version)s, which is "
                "not published here with the same content."
            )
            % {"framework": catalogue.framework, "version": catalogue.version}
        ]
    )


def _repeated(content: GoldSetFile) -> list[str]:
    problems = []
    if len(set(content.documents)) < len(content.documents):
        problems.append(_("The file lists a document twice."))
    problems.extend(
        _("Labeller %(number)d has the same label or mark twice.") % {"number": number}
        for number, labeller in enumerate(content.labellers, start=1)
        if len({*labeller.readings, *labeller.labels})
        < len(labeller.readings) + len(labeller.labels)
    )
    return problems


def _unmatched(
    number: int, labeller: FileLabeller, matched: _Matched, listed: set[str]
) -> Iterable[str]:
    """A problem for each label and mark of the labeller that matches nothing here. One on a
    document the file lists and this organisation lacks is not repeated: that document is
    reported once, as missing."""
    entries: list[FileReading | FileLabel] = [*labeller.readings, *labeller.labels]
    for entry in entries:
        place = {"number": number, "requirement": entry.requirement, "document": entry.document}
        if entry.requirement not in matched.requirements:
            yield (
                _(
                    "Labeller %(number)d: the catalogue version has no requirement "
                    "%(requirement)s (document %(document)s)."
                )
                % place
            )
        if entry.document not in listed:
            yield (
                _(
                    "Labeller %(number)d: document %(document)s is not among the file's documents "
                    "(requirement %(requirement)s)."
                )
                % place
            )
    for label in labeller.labels:
        if label.document in matched.documents and label.passage not in matched.passages:
            yield (
                _(
                    "Labeller %(number)d: no passage of document %(document)s has the text hash "
                    "%(text_hash)s, occurrence %(occurrence)d (requirement %(requirement)s). The "
                    "document may have been cut into passages by another version of Kanon."
                )
                % {
                    "number": number,
                    "document": label.document,
                    "text_hash": label.text_hash,
                    "occurrence": label.occurrence,
                    "requirement": label.requirement,
                }
            )


def _store(gold_set: GoldSet, labeller: User, marked: FileLabeller, matched: _Matched) -> None:
    GoldReading.objects.bulk_create(
        GoldReading(
            organisation=gold_set.organisation,
            gold_set=gold_set,
            requirement=matched.requirements[reading.requirement],
            document=matched.documents[reading.document],
            labeller=labeller,
        )
        for reading in marked.readings
    )
    GoldLabel.objects.bulk_create(
        GoldLabel(
            organisation=gold_set.organisation,
            gold_set=gold_set,
            requirement=matched.requirements[label.requirement],
            passage_id=matched.passages[label.passage],
            labeller=labeller,
        )
        for label in marked.labels
    )
