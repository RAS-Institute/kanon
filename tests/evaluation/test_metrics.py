"""Recall, reciprocal rank and floor calibration against figures computed by hand."""

import pytest

from kanon.evaluation.metrics import (
    CUTOFFS,
    GoldPair,
    calibration,
    compare_languages,
    figures,
    figures_by_language,
)
from kanon.matching.parameters import RunParameters
from kanon_catalogue import wire

# Requirement 1 has three gold passages, at ranks 1 and 4 and not ranked; requirement 2 has one,
# at rank 2; requirement 3 has none.
GOLD = [
    GoldPair(1, 11, "en"),
    GoldPair(1, 14, "bg"),
    GoldPair(1, 99, None),
    GoldPair(2, 22, "bg"),
]
RANKINGS = {1: [11, 12, 13, 14, 15], 2: [21, 22, 23], 3: [31, 32]}


def at(measured: wire.Figures, k: int) -> tuple[int, float | None, float | None, float | None]:
    (found,) = [each for each in measured.at if each.k == k]
    return found.found, found.recall_micro, found.recall_macro, found.reciprocal_rank


@pytest.mark.parametrize(
    ("k", "expected"),
    [
        # Micro 1/4; macro (1/3 + 0) / 2; reciprocal rank (1 + 0) / 2.
        (1, (1, 0.25, 0.167, 0.5)),
        # Micro 2/4; macro (1/3 + 1) / 2; reciprocal rank (1 + 1/2) / 2.
        (3, (2, 0.5, 0.667, 0.75)),
        # Micro 3/4; macro (2/3 + 1) / 2.
        (5, (3, 0.75, 0.833, 0.75)),
        (10, (3, 0.75, 0.833, 0.75)),
    ],
)
def test_the_overall_figures_of_a_hand_computed_case(
    k: int, expected: tuple[int, float, float, float]
) -> None:
    assert at(figures(GOLD, RANKINGS), k) == expected


def test_no_cutoff_exceeds_the_passages_a_ranking_keeps() -> None:
    """A ranking is cut to that many, so recall at a higher cutoff would be recall at that number
    under another name."""
    assert max(CUTOFFS) <= RunParameters().proposals_per_requirement


def test_a_requirement_with_no_gold_pair_is_left_out_of_every_figure() -> None:
    with_it, without_it = figures(GOLD, RANKINGS), figures(GOLD, {1: RANKINGS[1], 2: RANKINGS[2]})

    assert with_it == without_it
    assert (with_it.gold_pairs, with_it.requirements) == (4, 2)


def test_a_requirement_whose_gold_passages_were_not_ranked_counts_as_nothing_found() -> None:
    measured = figures([*GOLD, GoldPair(3, 98, "en")], RANKINGS)

    assert at(measured, 1) == (1, 0.2, 0.111, 0.333)


def test_a_passage_two_people_marked_is_one_gold_pair() -> None:
    assert figures([*GOLD, GOLD[0]], RANKINGS) == figures(GOLD, RANKINGS)


def test_with_no_gold_pair_at_all_the_shares_are_undefined() -> None:
    assert at(figures([], RANKINGS), 5) == (0, None, None, None)


def test_passages_of_equal_score_count_at_the_place_the_ranking_gave_them() -> None:
    """The ranking breaks ties by passage id, so only the first of two equals is in the top 1."""
    first, second = (
        figures([GoldPair(1, 5, "en")], {1: [5, 6]}),
        figures([GoldPair(1, 6, "en")], {1: [5, 6]}),
    )

    assert (at(first, 1)[1], at(second, 1)[1]) == (1.0, 0.0)


def test_a_languages_figures_keep_the_rank_among_all_documents() -> None:
    english, bulgarian = figures_by_language(GOLD, RANKINGS, ["bg", "en", "bg"])[::-1]

    assert (bulgarian.language, bulgarian.documents, bulgarian.gold_pairs) == ("bg", 2, 2)
    # Passage 14 is the first Bulgarian passage of requirement 1, and stays at rank 4.
    assert at(bulgarian, 3) == (1, 0.5, 0.5, 0.25)
    assert at(bulgarian, 5) == (2, 1.0, 1.0, 0.375)
    assert at(english, 1) == (1, 1.0, 1.0, 1.0)


def test_documents_without_a_language_form_a_last_group_of_their_own() -> None:
    groups = figures_by_language(GOLD, RANKINGS, [None, "it", "en", None])

    assert [(group.language, group.documents, group.gold_pairs) for group in groups] == [
        ("en", 1, 1),
        ("it", 1, 0),
        (None, 2, 1),
    ]
    assert at(groups[1], 10) == (0, None, None, None)


def test_the_floors_run_from_cutting_no_gold_pair_to_cutting_every_one() -> None:
    gold = [GoldPair(1, 11, "en"), GoldPair(1, 12, "en"), GoldPair(2, 99, "en")]
    retrieved = {1: {11: 0.523, 12: 0.5, 13: 0.505}, 2: {21: 0.1}}

    measured = calibration(gold, retrieved)

    assert (measured.gold_pairs_retrieved, measured.others_retrieved) == (2, 2)
    assert [
        (each.floor_score, each.gold_pairs_cut, each.others_cut) for each in measured.floors
    ] == [(0.5, 0, 1), (0.51, 1, 2), (0.52, 1, 2), (0.53, 2, 2)]


def test_a_similarity_just_under_a_step_is_not_cut_by_the_lowest_floor() -> None:
    just_under = 0.29 - 2**-54

    measured = calibration([GoldPair(1, 11, "en")], {1: {11: just_under}})

    assert [(each.floor_score, each.gold_pairs_cut) for each in measured.floors] == [
        (0.28, 0),
        (0.29, 1),
    ]


def test_with_no_gold_pair_retrieved_there_is_no_floor_to_weigh() -> None:
    assert calibration([GoldPair(1, 99, "en")], {1: {11: 0.5}}).floors == []


def test_a_language_only_one_evaluation_ranked_is_compared_with_nothing() -> None:
    def measured(languages: list[str | None]) -> wire.EvaluationMetrics:
        return wire.EvaluationMetrics(
            documents=len(languages),
            documents_deleted=0,
            requirements=3,
            labellers=1,
            overall=figures(GOLD, RANKINGS),
            languages=figures_by_language(GOLD, RANKINGS, languages),
            calibration=calibration(GOLD, {}),
        )

    rows = compare_languages(measured(["en", "bg"]), measured(["bg"]))

    assert [
        (row.language, row.first is None, row.second is None) for row in rows if row.k == 1
    ] == [("bg", False, False), ("en", False, True)]
