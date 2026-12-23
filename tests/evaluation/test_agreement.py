"""Agreement figures against hand-computed cases."""

import pytest

from kanon.accounts.permissions import Role
from kanon.evaluation.agreement import Agreement
from kanon.evaluation.selectors import agreements_of, pairs_of
from tests.factories import label_pair, make_gold_set, make_member


def test_share_and_kappa_of_a_hand_computed_table() -> None:
    """Of 50 passages 20 + 15 answers agree, so 0.7 is observed; the first marks half and the
    second 0.6 of them, so 0.5 * 0.6 + 0.5 * 0.4 = 0.5 is expected; kappa = 0.2 / 0.5."""
    agreement = Agreement(both=20, only_first=5, only_second=10, neither=15)

    assert agreement.share == pytest.approx(20 / 35)
    assert agreement.kappa == pytest.approx(0.4)


def test_kappa_is_negative_when_the_labellers_agree_less_than_chance() -> None:
    assert Agreement(both=0, only_first=1, only_second=1, neither=0).kappa == pytest.approx(-1)


@pytest.mark.parametrize(
    ("agreement", "share"),
    [
        (Agreement(both=0, only_first=0, only_second=0, neither=0), None),
        (Agreement(both=0, only_first=0, only_second=0, neither=9), None),
        (Agreement(both=9, only_first=0, only_second=0, neither=0), 1.0),
    ],
    ids=["nothing read by both", "nothing marked", "everything marked"],
)
def test_kappa_is_undefined_when_there_is_only_one_answer(
    agreement: Agreement, share: float | None
) -> None:
    assert agreement.kappa is None
    assert agreement.share == share


@pytest.mark.django_db
def test_agreement_counts_only_the_documents_both_labellers_have_read() -> None:
    gold_set, first = make_gold_set([["a", "b", "c", "d"], ["e", "f"]])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    shared, first_only, untouched, _ = pairs_of(gold_set)
    label_pair(gold_set, shared, first, [0, 1])
    label_pair(gold_set, shared, second, [1, 2])
    label_pair(gold_set, first_only, first, [0])
    # Marked, but the second labeller has not read this document to its end.
    label_pair(gold_set, first_only, second, [0], read=False)

    ((agreement),) = agreements_of(gold_set)

    assert (agreement.first, agreement.second) == (first, second)
    assert agreement.requirements == [
        (shared.requirement, Agreement(both=1, only_first=1, only_second=1, neither=1)),
        (untouched.requirement, Agreement(both=0, only_first=0, only_second=0, neither=0)),
    ]


@pytest.mark.django_db
def test_a_single_labeller_has_no_agreement() -> None:
    gold_set, owner = make_gold_set([["a"]])
    label_pair(gold_set, pairs_of(gold_set)[0], owner, [0])

    assert agreements_of(gold_set) == []
