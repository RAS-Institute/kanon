"""The evaluation pages: where they exist, what they say about the figures, and who sets a floor."""

import re

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.documents.services.delete import delete
from kanon.evaluation.models import EvaluationRun, GoldSet
from kanon.evaluation.runner import evaluate
from kanon.evaluation.selectors import evaluations_of
from kanon.matching import spaces
from kanon.matching.models import EmbeddingSpace, RunState
from tests.evaluation.test_runner import (
    evaluated,
    frozen_set,
    imported_copy,
    marked_document,
    results,
)
from tests.factories import logged_in_member, make_gold_set

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_models_without_rerank")]


def evaluations_url(gold_set: GoldSet) -> str:
    return reverse("evaluation:evaluations", args=[gold_set.public_id])


def run_url(run: EvaluationRun, name: str = "evaluation") -> str:
    return reverse(f"evaluation:{name}", args=[run.gold_set.public_id, run.public_id])


def compare_url(first: EvaluationRun, second: EvaluationRun) -> str:
    path = reverse("evaluation:compare", args=[first.gold_set.public_id])
    return f"{path}?first={first.public_id}&second={second.public_id}"


def text_of(client: Client, url: str) -> str:
    """The page's text, without its markup and with single spaces."""
    page = client.get(url)
    assert page.status_code == 200
    return " ".join(re.sub(r"<[^>]*>", " ", page.content.decode()).split())


def staff_member(client: Client, organisation: Organisation) -> None:
    user = logged_in_member(client, organisation, Role.VIEWER)
    User.objects.filter(pk=user.pk).update(is_staff=True)


def test_a_reviewer_starts_an_evaluation_and_reads_its_figures(client: Client) -> None:
    gold_set, _ = frozen_set()
    logged_in_member(client, gold_set.organisation, Role.REVIEWER)

    started = client.post(evaluations_url(gold_set))
    (run,) = evaluations_of(gold_set)
    waiting = text_of(client, run_url(run))
    evaluate(run.pk, run.organisation_id)
    ready = text_of(client, run_url(run))

    assert started["Location"] == run_url(run)
    assert "The figures appear here once the evaluation is ready" in waiting
    # Language, documents, requirements with a pair, pairs, k, found, micro, macro, reciprocal rank.
    assert "All 2 1 1 5 1 1.000 1.000 1.000" in ready
    assert "Labellers 1" in ready
    assert "at least one labeller marked" in ready
    assert "A requirement with no gold pair has nothing to find: both means leave it out" in ready
    assert "Documents whose language is not set count in the overall figures" in ready
    assert "Floor score the figures were computed under None" in ready
    assert run.space.fingerprint in ready
    assert gold_set.catalogue_version.bundle_hash in ready


def test_the_page_says_the_figures_are_not_the_whole_sets_once_a_document_is_gone(
    client: Client,
) -> None:
    gold_set, owner = frozen_set()
    before = evaluated(gold_set, owner)
    delete(marked_document(gold_set), owner)
    after = evaluated(gold_set, owner)
    logged_in_member(client, gold_set.organisation, Role.VIEWER)

    page = text_of(client, run_url(after))
    compared = text_of(client, compare_url(before, after))

    assert "These are not figures of the whole gold set" in page
    assert "Documents deleted before this evaluation: 1," in page
    assert "Not defined" in page
    assert "These are not figures" not in text_of(client, run_url(before))
    assert "they measured different gold pairs" in compared


def test_two_evaluations_are_shown_side_by_side(client: Client) -> None:
    gold_set, owner = frozen_set()
    first = evaluated(gold_set, owner)
    EmbeddingSpace.objects.update(floor_score=1.5)
    second = evaluated(gold_set, owner)
    logged_in_member(client, gold_set.organisation, Role.VIEWER)

    page = text_of(client, compare_url(first, second))

    assert "All 5 1.000 0.000 1.000 0.000 1.000 0.000" in page
    assert "Not set 5 1.000 0.000" in page
    assert "they measured different gold pairs" not in page
    assert "Compare two evaluations" in text_of(client, evaluations_url(gold_set))


def test_a_comparison_needs_two_ready_evaluations_of_the_gold_set(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    logged_in_member(client, gold_set.organisation, Role.OWNER)
    client.post(evaluations_url(gold_set))
    queued = evaluations_of(gold_set).get(state=RunState.QUEUED)

    assert client.get(compare_url(run, queued)).status_code == 404
    assert client.get(compare_url(run, run).partition("&")[0]).status_code == 404


def test_a_refused_start_says_why_and_a_viewer_may_not_start(client: Client) -> None:
    gold_set, _ = make_gold_set([["Backups are tested."]])
    logged_in_member(client, gold_set.organisation, Role.OWNER)

    refused = client.post(evaluations_url(gold_set), follow=True).content.decode()
    logged_in_member(client, gold_set.organisation, Role.VIEWER)

    assert "Freeze it before evaluating against it" in refused
    assert client.post(evaluations_url(gold_set)).status_code == 403
    assert not evaluations_of(gold_set).exists()


def test_staff_set_the_floor_from_the_table_and_nobody_else_can(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    floor = results(run).calibration.floors[0]
    logged_in_member(client, gold_set.organisation, Role.OWNER)
    of_an_owner = client.get(run_url(run)).content.decode()
    refused = client.post(run_url(run, "floor"), {"floor_score": str(floor.floor_score)})
    untouched = EmbeddingSpace.objects.get().floor_score
    staff_member(client, gold_set.organisation)

    of_staff = client.get(run_url(run)).content.decode()
    client.post(run_url(run, "floor"), {"floor_score": "0.123"})
    not_offered = EmbeddingSpace.objects.get().floor_score
    client.post(run_url(run, "floor"), {"floor_score": str(floor.floor_score)})

    assert run_url(run, "floor") not in of_an_owner
    assert run_url(run, "floor") in of_staff
    assert refused.status_code == 403
    assert (untouched, not_offered) == (None, None)
    assert EmbeddingSpace.objects.get().floor_score == floor.floor_score
    row = f"{floor.floor_score:.2f} {floor.gold_pairs_cut} {floor.others_cut}"
    page = text_of(client, run_url(run))
    assert row in page
    assert f"Floor score of this embedding space now: {floor.floor_score:.2f}" in page


def test_staff_are_offered_no_floor_for_a_space_that_is_no_longer_current(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    floor = results(run).calibration.floors[0].floor_score
    staff_member(client, gold_set.organisation)
    outdated = "This is not the current embedding space"
    before = text_of(client, run_url(run))
    monkeypatch.setattr(spaces, "CHUNKER_VERSION", "next")

    page = client.get(run_url(run)).content.decode()
    posted = client.post(run_url(run, "floor"), {"floor_score": str(floor)}, follow=True)

    assert outdated not in before
    assert outdated in page
    assert run_url(run, "floor") not in page
    assert "The floor score is set" not in posted.content.decode()
    assert "would affect no later ranking" in posted.content.decode()


def test_the_results_say_who_imported_the_labels_and_nothing_for_a_set_labelled_here(
    client: Client,
) -> None:
    gold_set, owner = frozen_set()
    copy = imported_copy(gold_set, owner)
    here, imported = evaluated(gold_set, owner), evaluated(copy, owner)
    logged_in_member(client, gold_set.organisation, Role.VIEWER)

    unnamed = text_of(client, run_url(imported))
    User.objects.filter(pk=owner.pk).update(name="Ada Example")

    assert f"Imported from a file by {owner.email}" in unnamed
    assert "Imported from a file by Ada Example" in text_of(client, run_url(imported))
    assert "Imported from a file" not in text_of(client, run_url(here))


def test_a_member_of_one_organisation_reaches_no_evaluation_of_another(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    own_set, _ = make_gold_set([["Backups are tested."]])
    logged_in_member(client, own_set.organisation, Role.OWNER)
    # The other's evaluation asked for under the person's own gold set.
    through_own = reverse("evaluation:evaluation", args=[own_set.public_id, run.public_id])

    pages = [evaluations_url(gold_set), run_url(run), compare_url(run, run), through_own]
    assert [client.get(page).status_code for page in pages] == [404] * 4
    assert client.post(evaluations_url(gold_set)).status_code == 404
    staff_member(client, own_set.organisation)
    assert client.post(run_url(run, "floor"), {"floor_score": "none"}).status_code == 404
    assert evaluations_of(gold_set).count() == 1


def test_no_evaluation_page_exists_in_an_ordinary_organisation(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    logged_in_member(client, gold_set.organisation, Role.OWNER)
    Organisation.objects.filter(pk=gold_set.organisation_id).update(is_evaluation=False)

    pages = [evaluations_url(gold_set), run_url(run), compare_url(run, run)]
    assert [client.get(page).status_code for page in pages] == [404] * 3
    assert client.post(evaluations_url(gold_set)).status_code == 404
    assert client.post(run_url(run, "floor"), {"floor_score": "none"}).status_code == 404


def test_a_failed_evaluation_shows_its_reason(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = EvaluationRun.objects.create(
        organisation=gold_set.organisation,
        gold_set=gold_set,
        space=EmbeddingSpace.objects.get(),
        parameters={},
        started_by=owner,
        state=RunState.FAILED,
        failure_reason="The provider did not answer.",
    )
    logged_in_member(client, gold_set.organisation, Role.VIEWER)

    page = text_of(client, run_url(run))

    assert "The provider did not answer." in page
    assert "Reload the page" not in page
