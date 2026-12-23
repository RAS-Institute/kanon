"""How well a ranking finds what people marked: recall at k, reciprocal rank, and what a floor
score would cut. Pure functions of gold pairs, rankings and similarities.

A gold pair is a requirement and a passage that at least one labeller marked as evidence for it. How
each figure treats the two cases that have no obvious answer:

- a requirement with no gold pair has nothing to find. It adds nothing to the counts, and the
  means over requirements (macro recall and reciprocal rank) leave it out instead of counting it
  as 0 or 1;
- a document whose language is not set counts in the overall figures, and in a group of its own
  among the languages.

Every figure is computed as an exact fraction and rounded once, to `DECIMALS`, so that it depends on
no order of summation and every place that shows it shows the same digits (docs/ARCHITECTURE.md
constraint 9).
"""

import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

from kanon.matching.services.rank import is_under
from kanon_catalogue import wire

# None may exceed `RunParameters.proposals_per_requirement`: rankings are cut to that length, so a
# higher cutoff would show recall at that length under its own name. A test holds them together.
CUTOFFS: Final = (1, 3, 5, 10)
DECIMALS: Final = 3
# Candidate floor scores are whole multiples of 1 / FLOOR_STEPS.
FLOOR_STEPS: Final = 100


@dataclass(frozen=True)
class GoldPair:
    """A passage at least one labeller marked for the requirement, and its document's language."""

    requirement_id: int
    passage_id: int
    language: str | None


# The passage ids proposed for each requirement, by requirement id, best first.
type Rankings = Mapping[int, Sequence[int]]


def figures(gold: Collection[GoldPair], rankings: Rankings) -> wire.Figures:
    """Recall and reciprocal rank of the rankings over the gold pairs, at each cutoff."""
    wanted: dict[int, set[int]] = defaultdict(set)
    for pair in gold:
        wanted[pair.requirement_id].add(pair.passage_id)
    ranks = {
        requirement_id: [
            rank
            for rank, passage_id in enumerate(rankings.get(requirement_id, ()), start=1)
            if passage_id in passages
        ]
        for requirement_id, passages in wanted.items()
    }
    sizes = {requirement_id: len(passages) for requirement_id, passages in wanted.items()}
    return wire.Figures(
        gold_pairs=sum(sizes.values()),
        requirements=len(sizes),
        at=[_at(k, ranks, sizes) for k in CUTOFFS],
    )


def _at(k: int, ranks: Mapping[int, Sequence[int]], sizes: Mapping[int, int]) -> wire.FiguresAtK:
    """The figures at one cutoff, from the ranks of the gold passages each requirement's ranking
    holds, best first, and how many gold passages each requirement has."""
    found = {key: sum(rank <= k for rank in each) for key, each in ranks.items()}
    first = [
        Fraction(1, each[0]) if each and each[0] <= k else Fraction(0) for each in ranks.values()
    ]
    return wire.FiguresAtK(
        k=k,
        found=sum(found.values()),
        recall_micro=_ratio(sum(found.values()), sum(sizes.values())),
        recall_macro=_mean([Fraction(found[key], size) for key, size in sizes.items()]),
        reciprocal_rank=_mean(first),
    )


def _mean(shares: Sequence[Fraction]) -> float | None:
    return _ratio(sum(shares, Fraction(0)), len(shares))


def _ratio(part: Fraction | int, whole: int) -> float | None:
    return float(round(Fraction(part) / whole, DECIMALS)) if whole else None


def figures_by_language(
    gold: Collection[GoldPair], rankings: Rankings, languages: Iterable[str | None]
) -> list[wire.LanguageFigures]:
    """The figures over the gold pairs of each document language, given the language of every
    document ranked: by language code, the documents with none set last. A passage keeps the rank
    it has among the passages of all documents."""
    documents: dict[str | None, int] = defaultdict(int)
    for language in languages:
        documents[language] += 1
    return [
        wire.LanguageFigures(
            language=language,
            documents=documents[language],
            **dict(figures([pair for pair in gold if pair.language == language], rankings)),
        )
        for language in sorted(documents, key=lambda code: (code is None, code or ""))
    ]


def calibration(
    gold: Collection[GoldPair], retrieved: Mapping[int, Mapping[int, float]]
) -> wire.Calibration:
    """What each candidate floor score would cut of the passages retrieved without one, given
    their similarity by requirement id and passage id. What a floor cuts is
    `is_under`'s to say, as in the ranking.

    The candidates run from the highest that cuts no gold pair to the lowest that cuts every
    one, in steps of 1 / `FLOOR_STEPS`; there are none when no gold pair was retrieved. A gold
    pair that was not retrieved is missed under any floor, so it is not counted as cut."""
    pairs = {(pair.requirement_id, pair.passage_id) for pair in gold}
    of_gold: list[float] = []
    of_others: list[float] = []
    for requirement_id, similarities in retrieved.items():
        for passage_id, similarity in similarities.items():
            is_gold = (requirement_id, passage_id) in pairs
            (of_gold if is_gold else of_others).append(similarity)
    return wire.Calibration(
        gold_pairs_retrieved=len(of_gold),
        others_retrieved=len(of_others),
        floors=[
            wire.FloorFigures(
                floor_score=floor,
                gold_pairs_cut=sum(is_under(similarity, floor) for similarity in of_gold),
                others_cut=sum(is_under(similarity, floor) for similarity in of_others),
            )
            for floor in _candidate_floors(of_gold)
        ],
    )


def _candidate_floors(of_gold: Sequence[float]) -> list[float]:
    if not of_gold:
        return []
    # Fractions, because a float product may round across a step and cut the lowest gold pair.
    lowest = math.floor(Fraction(min(of_gold)) * FLOOR_STEPS)
    highest = math.floor(Fraction(max(of_gold)) * FLOOR_STEPS) + 1
    return [step / FLOOR_STEPS for step in range(lowest, highest + 1)]


@dataclass(frozen=True)
class ComparedFigures:
    """The figures of two evaluations at one cutoff: over all gold pairs, or over those of one
    language's documents. One of the two is None when that evaluation ranked no such document."""

    language: str | None
    k: int
    first: wire.FiguresAtK | None
    second: wire.FiguresAtK | None


def compare_overall(
    first: wire.EvaluationMetrics, second: wire.EvaluationMetrics
) -> list[ComparedFigures]:
    return _side_by_side(None, first.overall, second.overall)


def compare_languages(
    first: wire.EvaluationMetrics, second: wire.EvaluationMetrics
) -> list[ComparedFigures]:
    """The two evaluations language by language, in the order of `figures_by_language`."""
    of_first = {each.language: each for each in first.languages}
    of_second = {each.language: each for each in second.languages}
    return [
        row
        for language in sorted({*of_first, *of_second}, key=lambda code: (code is None, code or ""))
        for row in _side_by_side(language, of_first.get(language), of_second.get(language))
    ]


def _side_by_side(
    language: str | None, first: wire.Figures | None, second: wire.Figures | None
) -> list[ComparedFigures]:
    at_first = {} if first is None else {each.k: each for each in first.at}
    at_second = {} if second is None else {each.k: each for each in second.at}
    return [
        ComparedFigures(language, k, at_first.get(k), at_second.get(k))
        for k in sorted({*at_first, *at_second})
    ]
