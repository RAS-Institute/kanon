"""The ranking of one set of inputs: retrieval, the space's floor score and the rerank step.

An assessment run (`services.assess`) and an evaluation (`kanon.evaluation.runner`) both rank
through this module, so that what an evaluation measures is what a run proposes. It reads its inputs
and returns the ranking; what is kept of it, and where, is its caller's business. No score decides
anything: models only order the candidates (docs/ARCHITECTURE.md constraint 3).
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from kanon.accounts.models import Organisation
from kanon.ai import gateway
from kanon.ai.identity import AnsweringIdentity, ProfileIdentity
from kanon.ai.models import ModelRole
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalProvision,
    Requirement,
)
from kanon.catalogue.selectors import requirements_of
from kanon.matching.models import EmbeddingSpace
from kanon.matching.parameters import RunParameters
from kanon.matching.retrieval import (
    Candidate,
    Query,
    in_rank_order,
    merge,
    nearest,
    queries_for,
)
from kanon.matching.selectors import passage_texts, query_vectors, version_evidence_examples


@dataclass(frozen=True)
class Ranked:
    """A candidate in its final place, with the rerank model's score when the run reranked."""

    candidate: Candidate
    rerank_score: float | None


class Ordering(Protocol):
    """The rerank step (docs/ARCHITECTURE.md section 8, Strategy): how a requirement's candidates,
    already in order of similarity, are put in their final order."""

    @property
    def answered_by(self) -> AnsweringIdentity | None:
        """The profile whose model reranked, once one has; None when nothing was reranked."""
        ...

    def order(self, requirement: Requirement, candidates: Sequence[Candidate]) -> list[Ranked]:
        """The candidates to keep, in their final order."""
        ...


class SimilarityOrdering:
    """No rerank profile is active: the order of similarity stands."""

    answered_by: AnsweringIdentity | None = None

    def order(self, requirement: Requirement, candidates: Sequence[Candidate]) -> list[Ranked]:  # noqa: ARG002 -- the protocol's signature; similarity needs no requirement text
        return [Ranked(candidate, None) for candidate in candidates]


class RerankOrdering:
    """The rerank model scores the best `pool` candidates against the requirement's text, and
    they are put in order of that score; the rest are dropped. The model name a run stores
    comes from the identity the call returned."""

    def __init__(self, expected: ProfileIdentity, organisation: Organisation, pool: int) -> None:
        self._expected = expected
        self._organisation = organisation
        self._pool = pool
        self.answered_by: AnsweringIdentity | None = None

    def order(self, requirement: Requirement, candidates: Sequence[Candidate]) -> list[Ranked]:
        pool = list(candidates[: self._pool])
        if not pool:
            return []
        texts = passage_texts(self._organisation, [candidate.passage_id for candidate in pool])
        reranking = gateway.rerank(
            self._expected, requirement.text, [texts[candidate.passage_id] for candidate in pool]
        )
        self.answered_by = reranking.answered_by
        scored = zip(pool, reranking.scores, strict=True)
        return [Ranked(candidate, score) for candidate, score in in_rank_order(scored)]


def active_ordering(organisation: Organisation, parameters: RunParameters) -> Ordering:
    """The rerank step of the active rerank profile, or the order of similarity without one."""
    expected = gateway.active_identity(ModelRole.RERANK)
    if expected is None:
        return SimilarityOrdering()
    return RerankOrdering(expected, organisation, parameters.rerank_pool)


@dataclass(frozen=True)
class RankingInputs:
    """What a ranking reads, resolved once. The catalogue version is embedded in the space
    already, and so are the documents."""

    organisation: Organisation
    catalogue_version: CatalogueVersion
    space: EmbeddingSpace
    document_ids: Sequence[int]
    provisions: Sequence[NationalProvision]
    parameters: RunParameters


def retrieve(inputs: RankingInputs) -> Iterator[tuple[Requirement, list[Candidate]]]:
    """Each requirement of the catalogue version in catalogue order, with the passages nearest
    to its queries, merged, in order of similarity. No floor score is applied yet."""
    requirements = list(requirements_of(inputs.catalogue_version).order_by("position", "id"))
    examples = list(version_evidence_examples(inputs.catalogue_version))
    queries = {
        requirement.pk: queries_for(requirement, examples, inputs.provisions)
        for requirement in requirements
    }
    vectors = query_vectors(inputs.space, [query for each in queries.values() for query in each])
    for requirement in requirements:
        yield (
            requirement,
            _candidates(inputs, [(query, vectors[query]) for query in queries[requirement.pk]]),
        )


def _candidates(
    inputs: RankingInputs, queries: Sequence[tuple[Query, list[float]]]
) -> list[Candidate]:
    """The merged candidates of one requirement's queries, in order of similarity."""
    return merge(
        [
            (
                query,
                nearest(
                    inputs.space,
                    inputs.organisation,
                    inputs.document_ids,
                    vector,
                    inputs.parameters.k_per_query,
                ),
            )
            for query, vector in queries
        ]
    )


def keep_best(
    requirement: Requirement,
    candidates: Sequence[Candidate],
    ordering: Ordering,
    parameters: RunParameters,
    floor_score: float | None,
) -> list[Ranked]:
    """The requirement's best `proposals_per_requirement` candidates in their final order:
    those under the floor score are cut before the rerank step (none is while the floor is
    None)."""
    above = [each for each in candidates if not is_under(each.similarity, floor_score)]
    return ordering.order(requirement, above)[: parameters.proposals_per_requirement]


def is_under(similarity: float, floor_score: float | None) -> bool:
    """Whether a passage as similar as this is cut under the floor score."""
    return floor_score is not None and similarity < floor_score
