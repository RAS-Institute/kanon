"""Read queries over gold sets: what a labeller reads and has marked, how far each has come, and
how far they agree once the set is frozen; and the evaluation runs of a frozen set.

None of those a labeller sees reads a proposal, a score or a vector, and what a labeller is
shown is ordered by the catalogue, by title and by reading order: labels must not lean toward
what the ranking already finds.
"""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

from django.db.models import Count

from kanon.accounts.models import Organisation, User
from kanon.accounts.scoping import OrganisationScopedQuerySet
from kanon.catalogue.models import Requirement
from kanon.catalogue.selectors import requirements_of
from kanon.documents.models import Document, DocumentState, Passage, PassageGeneration
from kanon.documents.selectors import documents_of_organisation, passages_of_generation
from kanon.evaluation.agreement import Agreement
from kanon.evaluation.metrics import GoldPair
from kanon.evaluation.models import (
    EvaluationRun,
    GoldLabel,
    GoldReading,
    GoldSet,
    GoldSetDocument,
)


@dataclass(frozen=True)
class Pair:
    """A requirement and a document of a gold set: what a labeller reads and marks at a time."""

    requirement: Requirement
    document: GoldSetDocument

    @property
    def key(self) -> tuple[int, int]:
        return self.requirement.pk, self.document.document_id

    def __str__(self) -> str:
        return f"{self.requirement.key}, “{self.document.document.title}”"


def gold_sets_of_organisation(organisation: Organisation) -> OrganisationScopedQuerySet[GoldSet]:
    """The organisation's gold sets, newest first. Look up a gold set by `public_id` on this
    queryset, so that another organisation's identifier finds nothing (docs/ARCHITECTURE.md
    section 5)."""
    return (
        GoldSet.objects.for_organisation(organisation)
        .select_related("catalogue_version", "organisation", "imported_by")
        .order_by("-id")
    )


def documents_to_label(organisation: Organisation) -> OrganisationScopedQuerySet[Document]:
    """The organisation's ready documents, by title: those a gold set can hold."""
    return (
        documents_of_organisation(organisation)
        .filter(state=DocumentState.READY)
        .order_by("title", "id")
    )


def gold_documents(gold_set: GoldSet) -> OrganisationScopedQuerySet[GoldSetDocument]:
    """The gold set's documents that still exist, by title."""
    return (
        GoldSetDocument.objects.for_organisation(gold_set.organisation)
        .filter(gold_set=gold_set)
        .select_related("document__organisation")
        .order_by("document__title", "document_id")
    )


def pairs_of(gold_set: GoldSet) -> list[Pair]:
    """Every pair of the gold set in labelling order: by requirement in catalogue order, then by
    document title."""
    documents = list(gold_documents(gold_set))
    return [
        Pair(requirement, document)
        for requirement in requirements_of(gold_set.catalogue_version)
        for document in documents
    ]


def passages_to_label(document: GoldSetDocument) -> OrganisationScopedQuerySet[Passage]:
    """The document's passages as the gold set fixed them, in reading order."""
    return passages_of_generation(document.document, document.generation)


def labels_on(gold_set: GoldSet, pair: Pair, labeller: User) -> set[int]:
    """The ids of the passages this labeller has marked on the pair. Nobody else's: a labeller
    never sees another's labels while labelling."""
    labels = _labels(gold_set).filter(
        requirement=pair.requirement, passage__document=pair.document.document, labeller=labeller
    )
    return set(labels.values_list("passage_id", flat=True))


def has_read(gold_set: GoldSet, pair: Pair, labeller: User) -> bool:
    return (
        _readings(gold_set)
        .filter(requirement=pair.requirement, document=pair.document.document, labeller=labeller)
        .exists()
    )


def labellers_of(gold_set: GoldSet) -> list[User]:
    """Everyone who has marked anything in the gold set, in user id order. An export names them
    by their number in this list only."""
    marked = _labels(gold_set).order_by().values("labeller_id")
    read = _readings(gold_set).order_by().values("labeller_id")
    return list(User.objects.filter(pk__in=marked.union(read)).order_by("pk"))


def readings_by_labeller(gold_set: GoldSet) -> dict[int, set[tuple[int, int]]]:
    """The keys of the pairs each labeller has marked as read, by user id."""
    by_labeller: dict[int, set[tuple[int, int]]] = defaultdict(set)
    rows = _readings(gold_set).values_list("labeller_id", "requirement_id", "document_id")
    for labeller_id, requirement_id, document_id in rows:
        by_labeller[labeller_id].add((requirement_id, document_id))
    return dict(by_labeller)


def next_unread(gold_set: GoldSet, labeller: User, after: Pair | None = None) -> Pair | None:
    """The first pair after `after` in labelling order that the labeller has not marked as read,
    from the start again at the end; None once every pair is read."""
    pairs = pairs_of(gold_set)
    read = readings_by_labeller(gold_set).get(labeller.pk, set())
    keys = [pair.key for pair in pairs]
    start = keys.index(after.key) + 1 if after is not None and after.key in keys else 0
    return next((pair for pair in pairs[start:] + pairs[:start] if pair.key not in read), None)


def left_to_read(gold_set: GoldSet) -> list[Pair]:
    """The pairs that the labeller who has read most has not marked as read (the first by user
    id among equals); every pair while nobody has read any. Empty when one person has read them
    all, which freezing needs: two people who read half each do not make up for each other."""
    pairs = pairs_of(gold_set)
    readings = readings_by_labeller(gold_set)
    left = [
        [pair for pair in pairs if pair.key not in readings[labeller_id]]
        for labeller_id in sorted(readings)
    ]
    return min(left, key=len, default=pairs)


@dataclass(frozen=True)
class LabellerProgress:
    """How many of the gold set's pairs a labeller has marked as read; never what they marked."""

    labeller: User
    read: int


@dataclass(frozen=True)
class PairProgress:
    """Whether the person looking at the page has read the pair, and how many labellers have."""

    pair: Pair
    read_by_viewer: bool
    readers: int


@dataclass(frozen=True)
class Progress:
    """A gold set's progress: per labeller, and per requirement with its pairs in the order of
    `documents`."""

    documents: list[GoldSetDocument]
    labellers: list[LabellerProgress]
    rows: list[tuple[Requirement, list[PairProgress]]]

    @property
    def pairs(self) -> int:
        return len(self.documents) * len(self.rows)


def progress_of(gold_set: GoldSet, viewer: User) -> Progress:
    readings = readings_by_labeller(gold_set)
    by_requirement: dict[Requirement, list[PairProgress]] = defaultdict(list)
    for pair in pairs_of(gold_set):
        by_requirement[pair.requirement].append(
            PairProgress(
                pair,
                read_by_viewer=pair.key in readings.get(viewer.pk, set()),
                readers=sum(pair.key in read for read in readings.values()),
            )
        )
    return Progress(
        documents=list(gold_documents(gold_set)),
        labellers=[
            LabellerProgress(labeller, len(readings.get(labeller.pk, set())))
            for labeller in labellers_of(gold_set)
        ],
        rows=list(by_requirement.items()),
    )


@dataclass(frozen=True)
class LabellerAgreement:
    """How far two labellers agree, per requirement in catalogue order."""

    first: User
    second: User
    requirements: list[tuple[Requirement, Agreement]]


def agreements_of(gold_set: GoldSet) -> list[LabellerAgreement]:
    """The agreement of every two labellers of the gold set; none with a single labeller. For a
    requirement it covers the passages of the documents both have marked as read, and no others.
    Shown only once the set is frozen."""
    readings = readings_by_labeller(gold_set)
    marked = _marked_passages(gold_set)
    passages = _passage_counts(gold_set)
    requirements = list(requirements_of(gold_set.catalogue_version))

    def agreement(requirement: Requirement, first: User, second: User) -> Agreement:
        shared = readings.get(first.pk, set()) & readings.get(second.pk, set())
        documents = {document for key, document in shared if key == requirement.pk}
        by_first, by_second = (
            {
                passage
                for document in documents
                for passage in marked[labeller.pk, requirement.pk, document]
            }
            for labeller in (first, second)
        )
        return Agreement(
            both=len(by_first & by_second),
            only_first=len(by_first - by_second),
            only_second=len(by_second - by_first),
            neither=sum(passages[document] for document in documents) - len(by_first | by_second),
        )

    return [
        LabellerAgreement(
            first,
            second,
            [(requirement, agreement(requirement, first, second)) for requirement in requirements],
        )
        for first, second in combinations(labellers_of(gold_set), 2)
    ]


def _marked_passages(gold_set: GoldSet) -> dict[tuple[int, int, int], set[int]]:
    """The ids of the passages marked, by labeller, requirement and document id."""
    marked: dict[tuple[int, int, int], set[int]] = defaultdict(set)
    rows = _labels(gold_set).values_list(
        "labeller_id", "requirement_id", "passage__document_id", "passage_id"
    )
    for labeller_id, requirement_id, document_id, passage_id in rows:
        marked[labeller_id, requirement_id, document_id].add(passage_id)
    return marked


def _passage_counts(gold_set: GoldSet) -> dict[int, int]:
    """How many passages the gold set holds of each of its documents, by document id."""
    generations = {
        document.document_id: document.generation for document in gold_documents(gold_set)
    }
    rows = (
        Passage.objects.for_organisation(gold_set.organisation)
        .filter(document__in=generations)
        .order_by()
        .values_list("document_id", "chunker_version", "parser_version")
        .annotate(passages=Count("id"))
    )
    counts = dict.fromkeys(generations, 0)
    for document_id, chunker_version, parser_version, passages in rows:
        if generations[document_id] == PassageGeneration(chunker_version, parser_version):
            counts[document_id] = passages
    return counts


def labels_of_labeller(gold_set: GoldSet, labeller: User) -> OrganisationScopedQuerySet[GoldLabel]:
    """The labeller's labels in an order that no database id decides: by requirement in catalogue
    order, by the document's hash, then in reading order."""
    return (
        _labels(gold_set)
        .filter(labeller=labeller)
        .select_related("requirement")
        .order_by("requirement__position", "passage__document__sha256", "passage__ordinal")
    )


def readings_of_labeller(
    gold_set: GoldSet, labeller: User
) -> OrganisationScopedQuerySet[GoldReading]:
    """The labeller's marks, ordered as `labels_of_labeller`."""
    return (
        _readings(gold_set)
        .filter(labeller=labeller)
        .select_related("requirement", "document")
        .order_by("requirement__position", "document__sha256")
    )


def gold_pairs(gold_set: GoldSet) -> list[GoldPair]:
    """The requirement and passage pairs that at least one labeller marked, each once however
    many marked it. Call on a frozen set."""
    rows = (
        _labels(gold_set)
        .order_by("requirement_id", "passage_id")
        .values_list("requirement_id", "passage_id", "passage__document__language")
        .distinct()
    )
    # An empty language is one that is not set, as None is.
    return [
        GoldPair(requirement_id, passage_id, language or None)
        for requirement_id, passage_id, language in rows
    ]


def evaluations_of_organisation(
    organisation: Organisation,
) -> OrganisationScopedQuerySet[EvaluationRun]:
    """The organisation's evaluation runs, newest first. Look up a run by `public_id` on this
    queryset, so that another organisation's identifier finds nothing (docs/ARCHITECTURE.md
    section 5)."""
    return (
        EvaluationRun.objects.for_organisation(organisation)
        .select_related(
            "gold_set__catalogue_version",
            "gold_set__imported_by",
            "space",
            "organisation",
            "started_by",
        )
        .order_by("-id")
    )


def evaluations_of(gold_set: GoldSet) -> OrganisationScopedQuerySet[EvaluationRun]:
    """The gold set's evaluation runs, newest first."""
    return evaluations_of_organisation(gold_set.organisation).filter(gold_set=gold_set)


def _labels(gold_set: GoldSet) -> OrganisationScopedQuerySet[GoldLabel]:
    return GoldLabel.objects.for_organisation(gold_set.organisation).filter(gold_set=gold_set)


def _readings(gold_set: GoldSet) -> OrganisationScopedQuerySet[GoldReading]:
    return GoldReading.objects.for_organisation(gold_set.organisation).filter(gold_set=gold_set)
