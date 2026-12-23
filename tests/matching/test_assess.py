"""Assessment runs: created over published, frozen inputs, and ranked into proposals that the
same inputs always give again."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.ai.errors import ProviderResponseError, ProviderUnavailableError
from kanon.ai.identity import ModelNameSource
from kanon.ai.testing import FakeModels, use_fake_models
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalProvision,
    RecordType,
    Requirement,
)
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.models import PassageGeneration
from kanon.matching import spaces
from kanon.matching.errors import (
    CatalogueVersionNotPublishedError,
    DocumentNotEmbeddedError,
    EmbeddingSpaceClosedError,
    NoPublishedLayerError,
    RunNotFoundError,
)
from kanon.matching.models import (
    AssessmentRun,
    CatalogueEmbedding,
    Proposal,
    ProposalOrigin,
    RunState,
)
from kanon.matching.parameters import RunParameters
from kanon.matching.services.assess import ASSESS_TASK, assess
from kanon.matching.services.create_run import RunInputs, create_run
from kanon.matching.spaces import current_space
from kanon.matching.tasks import assess_job
from tests.factories import (
    current_generation,
    import_catalogue,
    import_published_catalogue,
    make_member,
    make_organisation,
    make_passage,
    make_ready_document,
    make_run,
    publish_counted,
    without_rerank,
)
from tests.kanon_catalogue.fixture_bundle import layer_version_copy, minimal_copy, replace_in
from tests.worker import queued_jobs, run_queued_jobs

# The minimal bundle's first requirement, verbatim, inside a passage of a policy.
INVENTORY = (
    "Each entity shall keep an up-to-date inventory of the network and information systems it "
    "operates, and the security team reviews it."
)
VISITORS = "Visitors sign the book at the front desk."
PASSWORDS = "Passwords are changed every ninety days."

PROVIDER_ERROR = "the provider answered with an error"

# The XX provision of the first requirement, rewritten in Italian for one test.
ENGLISH_PROVISION = "An operator keeps a list of its network and information systems"
ITALIAN_PROVISION = "Il gestore tiene un elenco dei propri sistemi informativi e di rete"
ITALIAN_PASSAGE = "Il gestore tiene un elenco aggiornato dei propri sistemi informativi e di rete."


def member_organisation(role: Role = Role.OWNER) -> tuple[Organisation, User]:
    organisation = make_organisation()
    return organisation, make_member(organisation, role)


def published_version() -> CatalogueVersion:
    return import_published_catalogue().catalogue_version


def requirement(version: CatalogueVersion, key: str) -> Requirement:
    return Requirement.objects.get(catalogue_version=version, key=key)


def proposals_of(run: AssessmentRun) -> list[Proposal]:
    return list(
        Proposal.objects.for_organisation(run.organisation)
        .filter(run=run)
        .order_by("requirement__position", "rank")
    )


def ranked_texts(run: AssessmentRun, version: CatalogueVersion, key: str) -> list[str]:
    target = requirement(version, key)
    return [
        proposal.passage.text for proposal in proposals_of(run) if proposal.requirement == target
    ]


def stored_proposals(run: AssessmentRun) -> str:
    """The run's proposals as they are stored, serialised."""
    rows = (
        Proposal.objects.for_organisation(run.organisation)
        .filter(run=run)
        .order_by("id")
        .values("requirement_id", "passage_id", "rank", "similarity", "rerank_score", "drivers")
    )
    return json.dumps(list(rows), sort_keys=True)


def run_over(
    texts: Sequence[str], member_states: Sequence[str] = ()
) -> tuple[AssessmentRun, CatalogueVersion]:
    """A run of one new organisation's document of `texts` against the published minimal
    catalogue, ranked."""
    version = published_version()
    organisation, owner = member_organisation()
    document = make_ready_document(organisation, owner, texts)
    run = make_run(owner, version, [document], member_states)
    assess(run.pk, organisation.pk)
    run.refresh_from_db()
    return run, version


def italian_provision_bundle(tmp_path: Path) -> Path:
    """The minimal bundle with XX's provision for the first requirement in Italian, quoted from
    an Italian line added to the national law's snapshot."""
    root = minimal_copy(tmp_path)
    snapshot = root / "snapshots/xx-example-law.txt"
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    snapshot.write_text(
        snapshot.read_text(encoding="utf-8") + f"\n{ITALIAN_PROVISION}.\n", encoding="utf-8"
    )
    after = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    replace_in(root, "sources/xx-example-law.yaml", before, after)
    replace_in(
        root,
        "national/xx/provisions/art1.yaml",
        f'language: en\n      verbatim: "{ENGLISH_PROVISION}"',
        f'language: it\n      verbatim: "{ITALIAN_PROVISION}"',
    )
    return root


# Ranking


@pytest.mark.django_db
def test_the_passage_containing_a_requirements_wording_ranks_first() -> None:
    with use_fake_models():
        without_rerank()
        run, version = run_over([VISITORS, PASSWORDS, INVENTORY])

    assert run.state == RunState.READY
    assert ranked_texts(run, version, "example:art1")[0] == INVENTORY
    first = proposals_of(run)[0]
    assert (first.rank, first.origin, first.rerank_score) == (1, ProposalOrigin.MACHINE, None)
    assert first.drivers[0] == {
        "kind": RecordType.REQUIREMENT,
        "record_id": requirement(version, "example:art1").pk,
        "similarity": first.similarity,
    }
    assert run.rerank_model_name is None


@pytest.mark.django_db
def test_passages_of_equal_similarity_rank_by_id() -> None:
    with use_fake_models():
        without_rerank()
        run, version = run_over([PASSWORDS, PASSWORDS, PASSWORDS])

    proposals = [
        p for p in proposals_of(run) if p.requirement == requirement(version, "example:art1")
    ]
    assert len({proposal.similarity for proposal in proposals}) == 1
    assert [proposal.passage_id for proposal in proposals] == sorted(
        proposal.passage_id for proposal in proposals
    )
    assert [proposal.rank for proposal in proposals] == [1, 2, 3]


@pytest.mark.django_db
def test_a_run_stores_at_most_the_parameters_number_of_proposals_per_requirement() -> None:
    texts = [f"Policy line {n} on backups." for n in range(12)]
    with use_fake_models():
        without_rerank()
        run, version = run_over(texts)

    limit = RunParameters().proposals_per_requirement
    for key in ("example:art1", "example:art2"):
        assert len(ranked_texts(run, version, key)) == limit
    assert run.parameters == RunParameters().as_json()


@pytest.mark.django_db
def test_a_national_provision_drives_a_match_for_a_passage_in_its_language(tmp_path: Path) -> None:
    with use_fake_models():
        without_rerank()
        result = import_published_catalogue(italian_provision_bundle(tmp_path))
        version = result.catalogue_version
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [VISITORS, ITALIAN_PASSAGE])
        run = make_run(owner, version, [document], ["XX"])
        assess(run.pk, organisation.pk)

    provision = NationalProvision.objects.get(
        layer_version__catalogue_version=version, language="it"
    )
    first = proposals_of(run)[0]
    assert first.passage.text == ITALIAN_PASSAGE
    assert first.drivers[0]["kind"] == RecordType.NATIONAL_PROVISION
    assert first.drivers[0]["record_id"] == provision.pk


@pytest.mark.django_db
def test_the_rerank_model_reorders_and_both_scores_are_kept() -> None:
    with use_fake_models() as fakes:
        fakes.reranker.scores = {VISITORS: 0.9, INVENTORY: 0.2}
        run, version = run_over([INVENTORY, VISITORS])

    first, second = (
        p for p in proposals_of(run) if p.requirement == requirement(version, "example:art1")
    )
    assert (first.passage.text, first.rerank_score) == (VISITORS, 0.9)
    assert (second.passage.text, second.rerank_score) == (INVENTORY, 0.2)
    assert first.similarity is not None
    assert second.similarity is not None
    assert second.similarity > first.similarity
    assert (run.rerank_model_name, run.rerank_model_name_source) == (
        "fake-rerank",
        ModelNameSource.NAMED_IN_CALL,
    )


@pytest.mark.django_db
def test_proposals_under_the_spaces_floor_score_are_not_stored() -> None:
    with use_fake_models():
        without_rerank()
        space = current_space()
        assert space is not None
        space.floor_score = 0.5
        space.save()
        run, version = run_over([VISITORS, PASSWORDS, INVENTORY])

    assert ranked_texts(run, version, "example:art1") == [INVENTORY]
    assert all((proposal.similarity or 0) >= 0.5 for proposal in proposals_of(run))


@pytest.mark.django_db
def test_running_twice_gives_byte_identical_proposals() -> None:
    with use_fake_models() as fakes:
        fakes.reranker.scores = {PASSWORDS: 0.5}
        run, _ = run_over([VISITORS, PASSWORDS, INVENTORY, PASSWORDS])
        first = stored_proposals(run)

        assess(run.pk, run.organisation_id)

    assert stored_proposals(run) == first


@pytest.mark.django_db
def test_a_later_passage_generation_does_not_change_a_runs_proposals() -> None:
    with use_fake_models():
        without_rerank()
        run, _ = run_over([VISITORS, INVENTORY])
        before = stored_proposals(run)
        document = run.documents.for_organisation(run.organisation).get()
        later = PassageGeneration("later", current_generation(document).parser_version)
        make_passage(document, 0, INVENTORY, generation=later)
        document.mark_ready(later)

        assess(run.pk, run.organisation_id)

    assert stored_proposals(run) == before


@pytest.mark.django_db
def test_the_run_embeds_its_catalogue_version_in_its_space_before_ranking() -> None:
    with use_fake_models():
        without_rerank()
        run, version = run_over([INVENTORY])

    embedded = CatalogueEmbedding.objects.filter(
        space=run.space, record_type=RecordType.REQUIREMENT
    )
    assert set(embedded.values_list("record_id", flat=True)) == set(
        Requirement.objects.filter(catalogue_version=version).values_list("id", flat=True)
    )


# Creating a run


@pytest.mark.django_db
def test_a_run_freezes_its_inputs_records_an_event_and_queues_its_job() -> None:
    with use_fake_models():
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])

        run = make_run(owner, version, [document], ["XX"])

        assert run.space == current_space()
    assert (run.state, run.catalogue_version, run.started_by) == (RunState.QUEUED, version, owner)
    assert list(run.documents.for_organisation(organisation)) == [document]
    assert [layer.member_state for layer in run.national_layers.all()] == ["XX"]
    event = AuditEvent.objects.get(action=actions.ASSESSMENT_RUN_CREATED)
    assert (event.actor, event.target_id) == (owner, str(run.pk))
    (job,) = queued_jobs(ASSESS_TASK)
    assert job.args == {"run_id": run.pk, "organisation_id": organisation.pk}


@pytest.mark.django_db
def test_a_run_over_an_unpublished_catalogue_version_is_refused() -> None:
    with use_fake_models():
        version = import_catalogue().catalogue_version
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])

        with pytest.raises(CatalogueVersionNotPublishedError):
            make_run(owner, version, [document])

    assert not AssessmentRun.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
def test_a_run_records_the_published_layer_and_not_the_withdrawn_one(tmp_path: Path) -> None:
    with use_fake_models():
        version = published_version()
        corrected = import_catalogue(layer_version_copy(tmp_path, "0.2")).layers[0].layer_version
        publish_counted(corrected)
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])

        run = make_run(owner, version, [document], ["XX"])

    assert list(run.national_layers.all()) == [corrected]


@pytest.mark.django_db
def test_a_member_state_without_a_published_layer_is_refused() -> None:
    with use_fake_models():
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])

        with pytest.raises(NoPublishedLayerError):
            make_run(owner, version, [document], ["YY"])


@pytest.mark.django_db
def test_a_document_not_yet_embedded_is_refused() -> None:
    with use_fake_models():
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])

        with pytest.raises(DocumentNotEmbeddedError):
            create_run(organisation, owner, RunInputs("Run", version, [], [document]))


@pytest.mark.django_db
def test_a_viewer_cannot_start_a_run() -> None:
    with use_fake_models():
        version = published_version()
        organisation, owner = member_organisation()
        viewer = make_member(organisation, Role.VIEWER)
        document = make_ready_document(organisation, owner, [INVENTORY])

        with pytest.raises(CapabilityRequiredError):
            make_run(viewer, version, [document])


# The job


@pytest.mark.usefixtures("committed_db")
def test_the_worker_ranks_a_queued_run() -> None:
    with use_fake_models():
        without_rerank()
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [VISITORS, INVENTORY])
        run = make_run(owner, version, [document])

        run_queued_jobs()

        run.refresh_from_db()
        assert run.state == RunState.READY
        assert ranked_texts(run, version, "example:art1")[0] == INVENTORY


@pytest.mark.django_db
def test_a_provider_failure_fails_the_run_with_a_reason_a_person_can_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with use_fake_models() as fakes:
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])
        run = make_run(owner, version, [document])
        fail_embedding(fakes, monkeypatch)

        with pytest.raises(ProviderUnavailableError) as raised:
            assess_job(run_id=run.pk, organisation_id=organisation.pk)

    run.refresh_from_db()
    assert (run.state, run.failure_reason) == (RunState.FAILED, str(raised.value))
    assert not Proposal.objects.for_organisation(organisation).exists()


@pytest.mark.django_db
def test_a_run_on_a_space_of_an_earlier_text_rule_fails_and_says_to_start_a_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with use_fake_models():
        version = published_version()
        organisation, owner = member_organisation()
        document = make_ready_document(organisation, owner, [INVENTORY])
        with monkeypatch.context() as before_the_change:
            before_the_change.setattr(spaces, "TEXT_RULE", "as_stored")
            run = make_run(owner, version, [document])

        with pytest.raises(EmbeddingSpaceClosedError) as raised:
            assess_job(run_id=run.pk, organisation_id=organisation.pk)

    run.refresh_from_db()
    assert (run.state, run.failure_reason) == (RunState.FAILED, str(raised.value))
    assert "Start a new run." in run.failure_reason


def fail_embedding(fakes: FakeModels, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_texts: Sequence[str]) -> list[list[float]]:
        raise ProviderResponseError(PROVIDER_ERROR)

    monkeypatch.setattr(fakes.embedder, "embed", refuse)


# Isolation (docs/ARCHITECTURE.md section 5)


@pytest.mark.django_db
def test_a_run_of_one_organisation_neither_reads_nor_reaches_anothers_documents() -> None:
    with use_fake_models():
        without_rerank()
        version = published_version()
        organisation, owner = member_organisation()
        own = make_ready_document(organisation, owner, [INVENTORY])
        other_organisation, other_owner = member_organisation()
        theirs = make_ready_document(other_organisation, other_owner, [INVENTORY, INVENTORY])
        other_run = make_run(other_owner, version, [theirs])

        run = make_run(owner, version, [own])
        assess(run.pk, organisation.pk)

        with pytest.raises(DocumentNotFoundError):
            create_run(organisation, owner, RunInputs("Run", version, [], [theirs]))
        with pytest.raises(RunNotFoundError):
            assess(other_run.pk, organisation.pk)

    own_passage = own.passages.for_organisation(organisation).get()
    assert {proposal.passage_id for proposal in proposals_of(run)} == {own_passage.pk}
    assert list(AssessmentRun.objects.for_organisation(organisation)) == [run]
    assert not Proposal.objects.for_organisation(other_organisation).exists()
    assert AssessmentRun.objects.for_organisation(other_organisation).get().state == RunState.QUEUED
