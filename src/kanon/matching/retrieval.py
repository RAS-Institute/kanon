"""Retrieval for an assessment run: the queries of a requirement, the passages nearest to each,
and one ranked list per requirement. Pure functions, and one query.

Every order here ends on the passage id, ascending, so that equal scores always rank the same way
(docs/ARCHITECTURE.md constraint 9).
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from pgvector.django import CosineDistance  # type: ignore[import-untyped]  # pgvector ships no type information

from kanon.accounts.models import Organisation
from kanon.catalogue.models import EvidenceExample, NationalProvision, RecordType, Requirement
from kanon.matching.models import EmbeddingSpace, PassageEmbedding

# The queries kept as what drove a passage's place.
MAX_DRIVERS: Final = 3


@dataclass(frozen=True)
class Query:
    """A catalogue record whose verbatim text, embedded as a query, searches the passages."""

    kind: RecordType
    record_id: int


@dataclass(frozen=True)
class Hit:
    """A passage found by one query, and its cosine similarity to that query."""

    passage_id: int
    similarity: float


@dataclass(frozen=True)
class Driver:
    """A query that found a passage, and how similar the passage is to it."""

    kind: str
    record_id: int
    similarity: float

    def as_json(self) -> dict[str, object]:
        return {"kind": self.kind, "record_id": self.record_id, "similarity": self.similarity}


@dataclass(frozen=True)
class Candidate:
    """A passage for a requirement: its similarity is the highest over the requirement's
    queries, and `drivers` the up to three queries most similar to it, most similar first."""

    passage_id: int
    similarity: float
    drivers: tuple[Driver, ...]


def queries_for(
    requirement: Requirement,
    examples: Iterable[EvidenceExample],
    provisions: Iterable[NationalProvision],
) -> list[Query]:
    """The queries of the requirement: its text, each of its evidence examples, and each of its
    provisions among `provisions` (those of the layers a run chose). A provision with no text
    (`none_found`) has nothing to search with."""
    return [
        Query(RecordType.REQUIREMENT, requirement.pk),
        *(
            Query(RecordType.EVIDENCE_EXAMPLE, example.pk)
            for example in examples
            if example.requirement_id == requirement.pk
        ),
        *(
            Query(RecordType.NATIONAL_PROVISION, provision.pk)
            for provision in provisions
            if provision.requirement_id == requirement.pk and provision.text
        ),
    ]


def nearest(
    space: EmbeddingSpace,
    organisation: Organisation,
    document_ids: Sequence[int],
    query_vector: Sequence[float],
    k: int,
) -> list[Hit]:
    """The `k` passages of the documents nearest to the query vector in the space, by cosine
    distance, nearest first.

    An exact scan, filtered in SQL by organisation, space and documents before
    it is ordered: another organisation's passages are never compared, even when their text is
    the same."""
    rows = (
        PassageEmbedding.objects.for_organisation(organisation)
        .filter(space=space, passage__document_id__in=document_ids)
        .annotate(distance=CosineDistance("vector", query_vector))
        .order_by("distance", "passage_id")
        .values_list("passage_id", "distance")[:k]
    )
    return [Hit(passage_id, 1.0 - distance) for passage_id, distance in rows]


def merge(results: Sequence[tuple[Query, Sequence[Hit]]]) -> list[Candidate]:
    """One candidate per passage found by any query, in rank order by similarity. Among
    queries equally similar to a passage, the earlier query (`queries_for`'s order) drives."""
    found: dict[int, list[tuple[float, int, Query]]] = defaultdict(list)
    for position, (query, hits) in enumerate(results):
        for hit in hits:
            found[hit.passage_id].append((hit.similarity, position, query))
    candidates = []
    for passage_id, matches in found.items():
        best = sorted(matches, key=lambda match: (-match[0], match[1]))[:MAX_DRIVERS]
        drivers = tuple(Driver(query.kind, query.record_id, score) for score, _, query in best)
        candidates.append(Candidate(passage_id, best[0][0], drivers))
    return [candidate for candidate, _ in in_rank_order((c, c.similarity) for c in candidates)]


def in_rank_order(scored: Iterable[tuple[Candidate, float]]) -> list[tuple[Candidate, float]]:
    """Candidates with a score each, highest score first; equal scores by passage id,
    ascending."""
    return sorted(scored, key=lambda pair: (-pair[1], pair[0].passage_id))
