"""Read queries over embeddings, and over a run's proposals, the decisions on them and their
explanations. Every query over a vector names one space.

The passages that belong in a space are those of each ready document's current generation,
when that generation was cut by the chunker and parser versions the space records: a document
read under other versions waits for a reading under the space's (`manage.py reingest`) before
its passages are embedded there, so a space never holds vectors of passages it does not
describe.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import reduce
from operator import or_
from typing import Final

from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, QuerySet

from kanon.accounts.models import Organisation
from kanon.accounts.scoping import OrganisationScopedQuerySet
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
)
from kanon.catalogue.selectors import (
    RecordValidation,
    evidence_examples_of,
    latest_decisions,
    published_layers,
    published_versions,
    requirements_of,
)
from kanon.documents.models import Document, DocumentState, Passage
from kanon.documents.selectors import documents_of_organisation
from kanon.matching.coverage import Coverage, ReviewedProposal, ReviewState, coverage
from kanon.matching.models import (
    COVERAGE_STATUS_WORDING,
    AssessmentRun,
    CatalogueEmbedding,
    Decision,
    EmbeddingFailure,
    EmbeddingSpace,
    PassageEmbedding,
    Proposal,
    Rationale,
    ReviewVerdict,
    RunDocument,
    StatusWording,
)
from kanon.matching.retrieval import Query

# The text search configuration of the search for a passage to add by hand: `simple` lowercases
# and splits words without stemming for one language, because documents come in any language.
SEARCH_CONFIG: Final = "simple"
SEARCH_RESULTS: Final = 20

# A decision's evidence examples in catalogue order.
_EXAMPLES_IN_ORDER = Prefetch(
    "evidence_examples", queryset=EvidenceExample.objects.order_by("position", "id")
)

# A passage of its document's current generation.
_CURRENT_GENERATION = Q(
    chunker_version=F("document__chunker_version"), parser_version=F("document__parser_version")
)


@dataclass(frozen=True)
class EmbeddingProgress:
    """How many of a document's current passages have a vector in a space."""

    passages: int
    embedded: int

    @property
    def complete(self) -> bool:
        return self.embedded == self.passages


def embedding_progress(
    organisation: Organisation, space: EmbeddingSpace
) -> dict[int, EmbeddingProgress]:
    """For each of the organisation's ready documents that has passages, by document id: the
    passages of its current generation, and how many of them have a vector in the space. A
    document whose current generation is not the space's counts as not embedded. One query."""
    rows = (
        Passage.objects.for_organisation(organisation)
        .filter(_CURRENT_GENERATION, document__state=DocumentState.READY)
        .values("document_id")
        .annotate(passages=Count("id"), embedded=Count("id", filter=Exists(_embeddings_in(space))))
        .order_by("document_id")
    )
    return {row["document_id"]: EmbeddingProgress(row["passages"], row["embedded"]) for row in rows}


@dataclass(frozen=True)
class DocumentProgress:
    """A ready document of the organisation and how far it is embedded in the current space;
    None while no embed profile is active. A run can read it once it is wholly embedded.
    `failure` says why the latest attempt to embed it failed, if it did."""

    document: Document
    progress: EmbeddingProgress | None
    failure: EmbeddingFailure | None = None

    @property
    def selectable(self) -> bool:
        return self.progress is not None and self.progress.complete


def ready_documents(organisation: Organisation) -> OrganisationScopedQuerySet[Document]:
    """The organisation's ready documents, by title: those a run may be asked to read."""
    return (
        documents_of_organisation(organisation)
        .filter(state=DocumentState.READY)
        .order_by("title", "id")
    )


def documents_to_assess(
    organisation: Organisation, space: EmbeddingSpace | None
) -> list[DocumentProgress]:
    """The organisation's ready documents by title, each with its embedding progress in the
    space and the failure of its latest attempt there: what the start-run page offers, so that a
    person sees why a document cannot be chosen yet."""
    documents = ready_documents(organisation)
    if space is None:
        return [DocumentProgress(document, None) for document in documents]
    progress = embedding_progress(organisation, space)
    failures = {
        failure.document_id: failure
        for failure in EmbeddingFailure.objects.for_organisation(organisation).filter(space=space)
    }
    return [
        DocumentProgress(
            document,
            progress.get(document.pk, EmbeddingProgress(0, 0)),
            failures.get(document.pk),
        )
        for document in documents
    ]


def version_to_offer(asked: int | None) -> CatalogueVersion | None:
    """The published catalogue version with id `asked`, else the newest published one; None
    while none is published. What the start-run page offers first."""
    versions = published_versions()
    found = None if asked is None else versions.filter(pk=asked).first()
    return found or versions.order_by("id").last()


def published_layer_member_states(catalogue_version: CatalogueVersion) -> list[str]:
    """The Member States with a published layer on the catalogue version, in order: those a run
    on it can cover (at most one published layer each)."""
    return sorted(published_layers(catalogue_version).values_list("member_state", flat=True))


def passages_to_embed(document: Document, space: EmbeddingSpace) -> list[Passage]:
    """The passages of the document's current generation that have no vector in the space, in
    reading order; none when that generation is not the space's or the document is not ready."""
    generation = space.generation_for(document.media_type)
    if document.state != DocumentState.READY or document.generation != generation:
        return []
    return list(
        Passage.objects.for_organisation(document.organisation)
        .filter(_CURRENT_GENERATION, document=document)
        .exclude(Exists(_embeddings_in(space)))
        .order_by("ordinal")
    )


def fully_embedded(document: Document, space: EmbeddingSpace) -> bool:
    """Whether the document is ready, its current generation is the space's, and every passage
    of that generation has a vector in the space: what an assessment run needs to read it."""
    return (
        document.state == DocumentState.READY
        and document.generation == space.generation_for(document.media_type)
        and not passages_to_embed(document, space)
    )


def query_vectors(space: EmbeddingSpace, queries: Iterable[Query]) -> dict[Query, list[float]]:
    """The vector in the space of each query's record, for the queries that have one."""
    wanted: dict[tuple[str, int], Query] = {
        (query.kind, query.record_id): query for query in queries
    }
    rows = CatalogueEmbedding.objects.filter(
        space=space,
        record_type__in={kind for kind, _ in wanted},
        record_id__in={record_id for _, record_id in wanted},
    ).values_list("record_type", "record_id", "vector")
    return {
        wanted[(kind, record_id)]: [float(value) for value in vector]
        for kind, record_id, vector in rows
        if (kind, record_id) in wanted
    }


def passage_texts(organisation: Organisation, passage_ids: Sequence[int]) -> dict[int, str]:
    """The text of each of the organisation's passages among `passage_ids`, by id."""
    rows = Passage.objects.for_organisation(organisation).filter(pk__in=passage_ids)
    return dict(rows.values_list("id", "text"))


def documents_awaiting_embedding(space: EmbeddingSpace) -> list[tuple[int, int]]:
    """(document id, organisation id) of every ready document, of any organisation, whose
    current generation is the space's and has a passage with no vector in it, in id order,
    except those Kanon has given up embedding there until a person asks (`EmbeddingFailure`).

    Reads across organisations (`all_organisations`) because the sweep that calls it serves
    them all; it returns ids only, and the job each pair is handed resolves the document again
    within its organisation (docs/ARCHITECTURE.md section 5)."""
    missing = Passage.all_organisations.filter(
        document=OuterRef("pk"),
        chunker_version=OuterRef("chunker_version"),
        parser_version=OuterRef("parser_version"),
    ).exclude(Exists(_embeddings_in(space)))
    given_up = EmbeddingFailure.all_organisations.filter(
        document=OuterRef("pk"), space=space, given_up=True
    )
    documents: QuerySet[Document] = Document.all_organisations.filter(
        _belongs_in(space), Exists(missing), ~Exists(given_up), state=DocumentState.READY
    )
    return list(documents.order_by("id").values_list("id", "organisation_id"))


def _embeddings_in(space: EmbeddingSpace) -> QuerySet[PassageEmbedding]:
    """The vector in the space of the passage of the enclosing query. Unscoped, because it is
    matched on that passage, which the enclosing query reads within its organisation or, in
    the sweep, across all of them by design."""
    return PassageEmbedding.all_organisations.filter(passage=OuterRef("pk"), space=space)


def _belongs_in(space: EmbeddingSpace) -> Q:
    """Documents whose current generation is the space's for their media type."""
    return reduce(
        or_,
        (
            Q(media_type=media_type, chunker_version=space.chunker_version, parser_version=version)
            for media_type, version in sorted(space.parser_versions.items())
        ),
        Q(pk__in=[]),
    )


def runs_of_organisation(organisation: Organisation) -> OrganisationScopedQuerySet[AssessmentRun]:
    """The organisation's runs, newest first. Look up a run by `public_id` on this queryset,
    so that another organisation's identifier finds nothing (docs/ARCHITECTURE.md section 5)."""
    return (
        AssessmentRun.objects.for_organisation(organisation)
        .select_related("catalogue_version", "space")
        .order_by("-id")
    )


def run_documents(run: AssessmentRun) -> OrganisationScopedQuerySet[Document]:
    """The documents the run reads that still exist, in id order."""
    chosen = RunDocument.objects.for_organisation(run.organisation).filter(run=run)
    return (
        Document.objects.for_organisation(run.organisation)
        .filter(pk__in=chosen.values("document_id"))
        .order_by("id")
    )


def run_layers(run: AssessmentRun) -> QuerySet[NationalLayerVersion]:
    """The national layer versions the run uses, in Member State order."""
    return run.national_layers.order_by("member_state", "id")


def run_provisions(run: AssessmentRun) -> QuerySet[NationalProvision]:
    """The provisions of the run's national layers, of every requirement: by layer in Member
    State order, then in catalogue order, with their source and layer. The one statement of
    "the run's national provisions" that the ranking, the overview and the review page read."""
    return (
        NationalProvision.objects.filter(layer_version__in=run.national_layers.all())
        .select_related("source", "layer_version")
        .order_by("layer_version__member_state", "layer_version_id", "position", "id")
    )


def requirement_provisions(
    run: AssessmentRun, requirement: Requirement
) -> QuerySet[NationalProvision]:
    """The run's national provisions linked to the requirement, in `run_provisions` order."""
    return run_provisions(run).filter(requirement=requirement)


def version_evidence_examples(version: CatalogueVersion) -> QuerySet[EvidenceExample]:
    """The evidence examples of the catalogue version, of every requirement, in catalogue order,
    with their source. The one statement of the examples a ranking searches with and a run's
    coverage counts."""
    return evidence_examples_of(version).order_by("requirement__position", "position", "id")


def requirement_evidence_examples(
    run: AssessmentRun, requirement: Requirement
) -> QuerySet[EvidenceExample]:
    """The requirement's evidence examples in the run's catalogue version, in catalogue order."""
    return version_evidence_examples(run.catalogue_version).filter(requirement=requirement)


@dataclass(frozen=True)
class ProposalReview:
    """A proposal and its latest decision, which is its state; None when no
    person has decided on it."""

    proposal: Proposal
    decision: Decision | None

    @property
    def verdict(self) -> ReviewVerdict | None:
        """`accepted` or `rejected`; None while undecided, which a reset returns it to."""
        if self.decision is None or self.decision.verdict == ReviewVerdict.RESET:
            return None
        return ReviewVerdict(self.decision.verdict)


def latest_review_decisions(
    organisation: Organisation, proposals: Iterable[Proposal]
) -> dict[int, Decision]:
    """The latest decision on each of the proposals that has one, by proposal id, with the
    evidence examples it names; one query for the decisions and one for their examples."""
    latest = (
        Decision.objects.for_organisation(organisation)
        .filter(proposal__in=[proposal.pk for proposal in proposals])
        .order_by("proposal_id", "-id")
        .distinct("proposal_id")
        .select_related("reviewer")
        .prefetch_related(_EXAMPLES_IN_ORDER)
    )
    return {decision.proposal_id: decision for decision in latest}


def proposals_under_review(run: AssessmentRun, requirement: Requirement) -> list[ProposalReview]:
    """The run's proposals for the requirement in rank order, each with its state."""
    proposals = list(
        Proposal.objects.for_organisation(run.organisation)
        .filter(run=run, requirement=requirement)
        .select_related("passage__document")
        .order_by("rank", "passage_id")
    )
    latest = latest_review_decisions(run.organisation, proposals)
    return [ProposalReview(proposal, latest.get(proposal.pk)) for proposal in proposals]


def decision_history(proposal: Proposal) -> list[Decision]:
    """Every decision on the proposal, oldest first."""
    return list(
        Decision.objects.for_organisation(proposal.organisation)
        .filter(proposal=proposal)
        .select_related("reviewer")
        .prefetch_related(_EXAMPLES_IN_ORDER)
        .order_by("id")
    )


def latest_rationale(proposal: Proposal) -> Rationale | None:
    """The proposal's latest explanation, in whatever state, or None when none was asked for.
    Only the review page reads it."""
    return (
        Rationale.objects.for_organisation(proposal.organisation)
        .filter(proposal=proposal)
        .order_by("-id")
        .first()
    )


def _reviewed(review: ProposalReview) -> ReviewedProposal:
    """The proposal as coverage reads it: its id, its state, and the evidence examples its
    acceptance names (prefetched with its latest decision)."""
    proposal_id = review.proposal.pk
    if review.decision is None or review.verdict is None:
        return ReviewedProposal(proposal_id, ReviewState.UNDECIDED)
    if review.verdict == ReviewVerdict.REJECTED:
        return ReviewedProposal(proposal_id, ReviewState.REJECTED)
    examples = frozenset(example.pk for example in review.decision.evidence_examples.all())
    return ReviewedProposal(proposal_id, ReviewState.ACCEPTED, examples)


@dataclass(frozen=True)
class RequirementCoverage:
    """A requirement of a run, its proposals in rank order with their states, and its coverage,
    computed from them (never stored)."""

    requirement: Requirement
    reviews: list[ProposalReview]
    coverage: Coverage

    @property
    def status_wording(self) -> StatusWording:
        return COVERAGE_STATUS_WORDING[self.coverage.status]

    @property
    def accepted(self) -> list[Proposal]:
        """The accepted proposals, in rank order: the evidence a person confirmed."""
        return [proposal for proposal, _ in self.accepted_with_decisions]

    @property
    def accepted_with_decisions(self) -> list[tuple[Proposal, Decision]]:
        """The accepted proposals, in rank order, each with the decision that accepted it."""
        accepted = set(self.coverage.accepted)
        return [
            (review.proposal, review.decision)
            for review in self.reviews
            if review.decision is not None and review.proposal.pk in accepted
        ]

    @property
    def accepted_example_ids(self) -> set[int]:
        """The evidence examples that have an accepted match."""
        return {example_id for example_id, by in self.coverage.covering.items() if by}

    @property
    def proposed(self) -> int:
        return len(self.reviews)

    @property
    def decided(self) -> int:
        return sum(1 for review in self.reviews if review.verdict is not None)

    @property
    def rejected(self) -> int:
        return sum(1 for review in self.reviews if review.verdict == ReviewVerdict.REJECTED)

    @property
    def undecided(self) -> int:
        """How many proposals await review; a reset returns one to them."""
        return sum(1 for review in self.reviews if review.verdict is None)


def requirement_coverage(
    requirement: Requirement, evidence_example_ids: Sequence[int], reviews: list[ProposalReview]
) -> RequirementCoverage:
    """The coverage of the requirement, whose evidence examples are given in catalogue order,
    by the proposals under review."""
    return RequirementCoverage(
        requirement,
        reviews,
        coverage(evidence_example_ids, [_reviewed(review) for review in reviews]),
    )


def run_coverage(run: AssessmentRun) -> list[RequirementCoverage]:
    """Each requirement of the run's catalogue version in catalogue order, with its coverage.
    Five queries, whatever the number of requirements, proposals and decisions: the
    requirements, their evidence examples, the proposals with their passages and documents,
    the latest decisions and the examples those name."""
    requirements = list(requirements_of(run.catalogue_version).order_by("position", "id"))
    examples: dict[int, list[int]] = defaultdict(list)
    for requirement_id, example_id in version_evidence_examples(run.catalogue_version).values_list(
        "requirement_id", "id"
    ):
        examples[requirement_id].append(example_id)
    proposals = list(
        Proposal.objects.for_organisation(run.organisation)
        .filter(run=run)
        .select_related("passage__document")
        .order_by("requirement_id", "rank", "passage_id")
    )
    latest = latest_review_decisions(run.organisation, proposals)
    reviews: dict[int, list[ProposalReview]] = defaultdict(list)
    for proposal in proposals:
        reviews[proposal.requirement_id].append(ProposalReview(proposal, latest.get(proposal.pk)))
    return [
        requirement_coverage(requirement, examples[requirement.pk], reviews[requirement.pk])
        for requirement in requirements
    ]


@dataclass(frozen=True)
class ChecklistRow:
    """An evidence example of a requirement, its validation, and whether an accepted proposal
    names it: a line of the review page's checklist."""

    validation: RecordValidation
    accepted: bool


def evidence_checklist(
    run: AssessmentRun, requirement: Requirement, reviews: list[ProposalReview]
) -> list[ChecklistRow]:
    """The requirement's evidence examples in catalogue order, each marked accepted when one
    of the proposals under review is accepted and names it."""
    examples = list(requirement_evidence_examples(run, requirement))
    accepted = requirement_coverage(
        requirement, [example.pk for example in examples], reviews
    ).accepted_example_ids
    return [
        ChecklistRow(validation, validation.record.pk in accepted)
        for validation in latest_decisions(examples)
    ]


@dataclass(frozen=True)
class OverviewRow:
    """A requirement's coverage, and for each national layer of the run, in the overview's
    column order, the provisions of that layer linked to the requirement with their validation
    state."""

    coverage: RequirementCoverage
    national: list[list[RecordValidation]]


@dataclass(frozen=True)
class RunOverview:
    """The requirements of a run against the Member States it covers: one column per national
    layer, in Member State order."""

    layers: list[NationalLayerVersion]
    rows: list[OverviewRow]


def run_overview(run: AssessmentRun) -> RunOverview:
    """The run's coverage with, per national layer, each requirement's national provisions,
    their relation and validation state. What the provisions say about the organisation's
    documents is not inferred: nothing here looks at a document's language or its passages. Three
    queries beyond `run_coverage`'s."""
    layers = list(run_layers(run))
    provisions = list(run_provisions(run))
    national: dict[tuple[int, int], list[RecordValidation]] = defaultdict(list)
    for provision, validation in zip(provisions, latest_decisions(provisions), strict=True):
        national[(provision.requirement_id, provision.layer_version_id)].append(validation)
    rows = [
        OverviewRow(
            entry,
            [national[(entry.requirement.pk, layer.pk)] for layer in layers],
        )
        for entry in run_coverage(run)
    ]
    return RunOverview(layers, rows)


@dataclass(frozen=True)
class PassageInContext:
    """A passage with the one before it and the one after it in its document's reading, where
    there are such passages."""

    before: Passage | None
    passage: Passage
    after: Passage | None


def passage_in_context(passage: Passage) -> PassageInContext:
    """The passage between its neighbours of the same generation of its document."""
    neighbours = {
        neighbour.ordinal: neighbour
        for neighbour in Passage.objects.for_organisation(passage.organisation).filter(
            document_id=passage.document_id,
            chunker_version=passage.chunker_version,
            parser_version=passage.parser_version,
            ordinal__in=[passage.ordinal - 1, passage.ordinal + 1],
        )
    }
    return PassageInContext(
        neighbours.get(passage.ordinal - 1), passage, neighbours.get(passage.ordinal + 1)
    )


def run_passages(run: AssessmentRun) -> OrganisationScopedQuerySet[Passage]:
    """The passages the run reads: those of its documents with a vector in its space, which
    are the generation the space describes (`passages_to_embed`)."""
    documents = RunDocument.objects.for_organisation(run.organisation).filter(run=run)
    return Passage.objects.for_organisation(run.organisation).filter(
        Exists(_embeddings_in(run.space)),
        document_id__in=documents.values("document_id"),
    )


def search_run_passages(run: AssessmentRun, words: str) -> list[Passage]:
    """The run's passages that match `words`, read as a web search (`websearch_to_tsquery`:
    quoted phrases, `or`, a leading `-` to exclude), best match first, then by id; at most
    `SEARCH_RESULTS` of them."""
    query = SearchQuery(words, search_type="websearch", config=SEARCH_CONFIG)
    vector = SearchVector("text", config=SEARCH_CONFIG)
    return list(
        run_passages(run)
        .annotate(found=vector, score=SearchRank(vector, query))
        .filter(found=query)
        .select_related("document")
        .order_by("-score", "id")[:SEARCH_RESULTS]
    )
