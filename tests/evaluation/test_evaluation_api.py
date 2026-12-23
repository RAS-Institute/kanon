"""The evaluation routes of the API: who may use them, and what they answer."""

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.evaluation.models import EvaluationRun, GoldSet
from kanon.evaluation.runner import evaluate
from kanon.evaluation.selectors import evaluations_of
from kanon_catalogue import wire
from tests.evaluation.test_runner import evaluated, frozen_set, imported_copy
from tests.factories import make_api_token, make_gold_set, make_member

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_models_without_rerank")]


def headers(
    user: User, organisation: Organisation | None, scope: Scope = Scope.EVALUATION_RUN
) -> dict[str, str]:
    issued = make_api_token(user, [scope], organisation)
    return {"Authorization": f"Bearer {issued.plaintext}"}


def runs_url(gold_set: GoldSet) -> str:
    return f"/api/v1/evaluation/gold-sets/{gold_set.public_id}/runs"


def run_url(run: EvaluationRun) -> str:
    return f"/api/v1/evaluation/runs/{run.public_id}"


def test_an_evaluation_is_started_and_read_with_a_token(client: Client) -> None:
    gold_set, owner = frozen_set()
    token = headers(owner, gold_set.organisation)

    started = client.post(runs_url(gold_set), headers=token)
    (run,) = evaluations_of(gold_set)
    evaluate(run.pk, run.organisation_id)
    ready = wire.EvaluationRun.model_validate_json(client.get(run_url(run), headers=token).content)

    assert started.status_code == 202
    queued = wire.EvaluationRun.model_validate_json(started.content)
    assert (queued.id, queued.state, queued.results) == (
        run.public_id,
        wire.EvaluationState.QUEUED,
        None,
    )
    assert ready.page == reverse("evaluation:evaluation", args=[gold_set.public_id, run.public_id])
    assert ready.results is not None
    provenance = ready.results.provenance
    assert ready.results.metrics.overall.gold_pairs == 1
    assert (provenance.catalogue_hash, provenance.catalogue_withdrawn) == (
        gold_set.catalogue_version.bundle_hash,
        False,
    )
    assert (provenance.space_fingerprint, provenance.rerank_model) == (run.space.fingerprint, None)


def test_the_provenance_names_who_imported_the_labels(client: Client) -> None:
    gold_set, owner = frozen_set()
    runs = [evaluated(gold_set, owner), evaluated(imported_copy(gold_set, owner), owner)]
    token = headers(owner, gold_set.organisation)

    replies = [client.get(run_url(run), headers=token).json() for run in runs]

    importers = [reply["results"]["provenance"]["labels_imported_by"] for reply in replies]
    assert importers == [None, owner.email]


def test_a_token_of_one_organisation_reaches_nothing_of_another(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    own_set, own_owner = make_gold_set([["Backups are tested."]])
    token = headers(own_owner, own_set.organisation)

    assert client.post(runs_url(gold_set), headers=token).status_code == 404
    assert client.get(run_url(run), headers=token).status_code == 404
    assert evaluations_of(gold_set).count() == 1


def test_a_token_of_an_ordinary_organisation_or_of_none_finds_nothing(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    User.objects.filter(pk=owner.pk).update(is_staff=True)
    owner.refresh_from_db()
    unbound = headers(owner, None)
    bound = headers(owner, gold_set.organisation)
    Organisation.objects.filter(pk=gold_set.organisation_id).update(is_evaluation=False)

    for token in (unbound, bound):
        assert client.post(runs_url(gold_set), headers=token).status_code == 404
        assert client.get(run_url(run), headers=token).status_code == 404


def test_the_routes_need_the_scope_and_a_role_that_may_start_runs(client: Client) -> None:
    gold_set, owner = frozen_set()
    run = evaluated(gold_set, owner)
    unscoped = headers(owner, gold_set.organisation, Scope.REPORTS_READ)
    viewer = headers(make_member(gold_set.organisation, Role.VIEWER), gold_set.organisation)

    assert client.post(runs_url(gold_set), headers=unscoped).status_code == 403
    assert client.get(run_url(run), headers=unscoped).status_code == 403
    refused = client.post(runs_url(gold_set), headers=viewer)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "capability_required")
    assert client.get(run_url(run)).status_code == 401


def test_an_open_gold_set_is_refused_with_a_reason(client: Client) -> None:
    gold_set, owner = make_gold_set([["Backups are tested."]])

    refused = client.post(runs_url(gold_set), headers=headers(owner, gold_set.organisation))

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "evaluation_refused"
    assert "Freeze it before evaluating" in refused.json()["error"]["message"]
