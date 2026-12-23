"""Embedding spaces and the embedding jobs: every vector is stored in the one space that
describes it, once, and can be rebuilt."""

import ast
import itertools
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from procrastinate.contrib.django import app
from procrastinate.jobs import Job

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.ai import services as ai_services
from kanon.ai.errors import ProfileNotActiveError, ProviderResponseError, ProviderUnavailableError
from kanon.ai.models import ModelProfile, ModelRole
from kanon.ai.residency import Region
from kanon.ai.services import ProviderDetails
from kanon.ai.testing import FakeModels, HashEmbedder, use_fake_models
from kanon.catalogue.models import CatalogueVersion, NationalProvision, RecordType
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.models import Document, PassageGeneration
from kanon.matching import spaces
from kanon.matching.errors import EmbeddingSpaceClosedError
from kanon.matching.models import CatalogueEmbedding, EmbeddingSpace, PassageEmbedding
from kanon.matching.selectors import EmbeddingProgress, embedding_progress
from kanon.matching.services.embed import (
    BATCH_SIZE,
    EMBED_DOCUMENT_TASK,
    defer_document_embedding,
    embed_catalogue,
    embed_document,
)
from kanon.matching.spaces import current_space
from kanon.matching.tasks import embed_document_job
from tests.factories import (
    current_generation,
    import_catalogue,
    make_document,
    make_member,
    make_model_profile,
    make_organisation,
    make_passage,
)
from tests.kanon_catalogue.fixture_bundle import minimal_copy, replace_in
from tests.worker import queued_jobs, run_queued_jobs

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PROVIDER_ERROR = "the provider answered with an error"


def ready_document(organisation: Organisation, owner: User, count: int) -> Document:
    """A ready document of the organisation with `count` passages in its current generation."""
    document = make_document(organisation, owner)
    for ordinal in range(count):
        make_passage(document, ordinal, f"Passage {ordinal} of document {document.pk} on backups.")
    document.mark_ready(current_generation(document))
    return document


def organisation_with_document(count: int) -> tuple[Organisation, Document]:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    return organisation, ready_document(organisation, owner, count)


def space() -> EmbeddingSpace:
    current = current_space()
    assert current is not None
    return current


def vectors_in(target: EmbeddingSpace, organisation: Organisation) -> dict[int, list[float]]:
    """The organisation's passage vectors in the space, by passage id."""
    rows = PassageEmbedding.objects.for_organisation(organisation).filter(space=target)
    return {row.passage_id: list(row.vector) for row in rows}


def activate_new_embed_profile(**fields: object) -> ModelProfile:
    """Another embed profile of the fake models' provider, made active as the operator would."""
    provider = ModelProfile.objects.filter(role=ModelRole.EMBED).latest("id").provider
    profile = make_model_profile(provider, ModelRole.EMBED, **fields)
    return ai_services.activate_profile(None, profile)


def embedding_calls(
    fakes: FakeModels, monkeypatch: pytest.MonkeyPatch, after_call: Callable[[int], None]
) -> None:
    """Call `after_call(n)` after the fake embedder's n-th call returns (counting from 1)."""
    embed = fakes.embedder.embed
    counter = itertools.count(1)

    def counted(texts: Sequence[str]) -> list[list[float]]:
        vectors = embed(texts)
        after_call(next(counter))
        return vectors

    monkeypatch.setattr(fakes.embedder, "embed", counted)


def progress_of(organisation: Organisation, target: EmbeddingSpace) -> EmbeddingProgress:
    """The organisation's progress over all its ready documents."""
    each = embedding_progress(organisation, target).values()
    return EmbeddingProgress(
        sum(progress.passages for progress in each), sum(progress.embedded for progress in each)
    )


@pytest.mark.django_db
def test_every_passage_of_the_current_generation_is_embedded_once() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(BATCH_SIZE * 2 + 3)

        stored = embed_document(document.pk, organisation.pk, space().pk)

        vectors = vectors_in(space(), organisation)
    texts = {
        passage.pk: passage.text for passage in document.passages.for_organisation(organisation)
    }
    assert stored == len(texts) == len(vectors)
    expected = HashEmbedder().embed(list(texts.values()))
    assert [pytest.approx(vectors[pk]) for pk in texts] == expected


@pytest.mark.django_db
def test_a_second_run_adds_nothing() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(5)
        embed_document(document.pk, organisation.pk, space().pk)
        before = vectors_in(space(), organisation)

        stored = embed_document(document.pk, organisation.pk, space().pk)

        assert stored == 0
        assert vectors_in(space(), organisation) == before


@pytest.mark.django_db
def test_passages_of_an_earlier_generation_are_not_embedded() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(2)
        earlier = PassageGeneration("0", current_generation(document).parser_version)
        make_passage(document, 0, "An earlier cut of the same text.", generation=earlier)

        embed_document(document.pk, organisation.pk, space().pk)

        embedded = PassageEmbedding.objects.for_organisation(organisation).values_list(
            "passage__chunker_version", flat=True
        )
        assert list(embedded) == [current_generation(document).chunker_version] * 2


@pytest.mark.django_db
def test_a_document_read_under_other_versions_than_the_spaces_waits_unembedded() -> None:
    with use_fake_models():
        organisation = make_organisation()
        document = make_document(organisation, make_member(organisation, Role.OWNER))
        other_versions = PassageGeneration("0", "0")
        make_passage(document, generation=other_versions)
        document.mark_ready(other_versions)

        stored = embed_document(document.pk, organisation.pk, space().pk)

        assert stored == 0
        assert progress_of(organisation, space()) == EmbeddingProgress(1, 0)


@pytest.mark.django_db
def test_a_new_profile_creates_a_new_space_and_leaves_the_old_vectors_untouched() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(3)
        old_space = space()
        embed_document(document.pk, organisation.pk, old_space.pk)
        old_vectors = vectors_in(old_space, organisation)

        activate_new_embed_profile(query_prefix="query: ", passage_prefix="passage: ")
        new_space = space()
        embed_document(document.pk, organisation.pk, new_space.pk)

        assert new_space.pk != old_space.pk
        assert vectors_in(old_space, organisation) == old_vectors
        assert len(vectors_in(new_space, organisation)) == 3
        assert vectors_in(new_space, organisation) != old_vectors


@pytest.mark.django_db
def test_a_provider_failure_keeps_the_batches_stored_before_it_and_a_rerun_finishes() -> None:
    with use_fake_models() as fakes, pytest.MonkeyPatch.context() as monkeypatch:
        organisation, document = organisation_with_document(BATCH_SIZE * 3)
        target = space()

        def fail_second(call: int) -> None:
            if call == 2:
                raise ProviderResponseError(PROVIDER_ERROR)

        embedding_calls(fakes, monkeypatch, fail_second)
        with pytest.raises(ProviderUnavailableError):
            embed_document(document.pk, organisation.pk, target.pk)

        assert len(vectors_in(target, organisation)) == BATCH_SIZE
        monkeypatch.undo()
        assert embed_document(document.pk, organisation.pk, target.pk) == BATCH_SIZE * 2
        assert progress_of(organisation, target).complete is True


def test_the_embedding_job_is_retried_on_a_provider_failure_but_not_on_a_profile_change() -> None:
    strategy = embed_document_job.retry_strategy
    assert strategy is not None
    job = Job(queue="default", lock=None, queueing_lock=None, task_name=EMBED_DOCUMENT_TASK)

    unavailable = ProviderUnavailableError("Example provider", "timed out")
    profile_changed = ProfileNotActiveError(ModelRole.EMBED, "model")
    assert strategy.get_retry_decision(exception=unavailable, job=job) is not None
    assert strategy.get_retry_decision(exception=profile_changed, job=job) is None


@pytest.mark.django_db
def test_switching_the_active_profile_between_batches_stores_nothing_of_the_second() -> None:
    with use_fake_models() as fakes, pytest.MonkeyPatch.context() as monkeypatch:
        organisation, document = organisation_with_document(BATCH_SIZE * 2)
        first_space = space()

        def switch_after_first(call: int) -> None:
            if call == 1:
                activate_new_embed_profile()

        embedding_calls(fakes, monkeypatch, switch_after_first)
        with pytest.raises(ProfileNotActiveError):
            embed_document(document.pk, organisation.pk, first_space.pk)

    rows = PassageEmbedding.objects.for_organisation(organisation)
    assert rows.count() == BATCH_SIZE
    assert set(rows.values_list("space_id", flat=True)) == {first_space.pk}


@pytest.mark.django_db
def test_moving_the_providers_endpoint_gives_a_new_space_and_keeps_the_old_vectors() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(3)
        old_space = space()
        embed_document(document.pk, organisation.pk, old_space.pk)
        old_vectors = vectors_in(old_space, organisation)
        provider = ModelProfile.objects.get(role=ModelRole.EMBED, is_active=True).provider
        moved = replace(ProviderDetails.of(provider), base_url="http://127.0.0.1:10/v1")
        ai_services.update_provider(None, provider, moved, declared_region=Region.LOCAL)

        assert current_space() is None
        activate_new_embed_profile()
        new_space = space()
        embed_document(document.pk, organisation.pk, new_space.pk)

        assert new_space.pk != old_space.pk
        assert vectors_in(old_space, organisation) == old_vectors
        assert len(vectors_in(new_space, organisation)) == 3


@pytest.mark.django_db
def test_changing_max_input_chars_gives_a_new_space_and_the_old_one_takes_no_more() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(3)
        old_space = space()
        embed_document(document.pk, organisation.pk, old_space.pk)
        old_vectors = vectors_in(old_space, organisation)
        ModelProfile.objects.filter(role=ModelRole.EMBED, is_active=True).update(
            max_input_chars=1000
        )
        later = ready_document(organisation, document.uploaded_by, 1)

        new_space = space()
        with pytest.raises(ProfileNotActiveError):
            embed_document(later.pk, organisation.pk, old_space.pk)

        assert new_space.pk != old_space.pk
        assert new_space.max_input_chars == 1000
        assert vectors_in(old_space, organisation) == old_vectors


@pytest.mark.django_db
def test_embedding_of_one_organisation_neither_reaches_nor_counts_anothers_passages() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(2)
        other, others_document = organisation_with_document(4)

        with pytest.raises(DocumentNotFoundError):
            embed_document(others_document.pk, organisation.pk, space().pk)
        embed_document(document.pk, organisation.pk, space().pk)

        assert not PassageEmbedding.objects.for_organisation(other).exists()
        assert progress_of(organisation, space()).passages == 2
        assert progress_of(other, space()).embedded == 0


@pytest.mark.django_db
def test_progress_counts_the_passages_with_a_vector_in_the_space() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(3)
        waiting = ready_document(organisation, document.uploaded_by, 2)
        embed_document(document.pk, organisation.pk, space().pk)

        by_document = embedding_progress(organisation, space())
        progress = progress_of(organisation, space())

    assert by_document == {
        document.pk: EmbeddingProgress(3, 3),
        waiting.pk: EmbeddingProgress(2, 0),
    }
    assert (progress.passages, progress.embedded, progress.complete) == (5, 3, False)


@pytest.mark.django_db
def test_the_sweep_defers_one_job_per_ready_document_with_passages_missing() -> None:
    with use_fake_models():
        organisation, waiting = organisation_with_document(2)
        owner = waiting.uploaded_by
        embedded = ready_document(organisation, owner, 1)
        embed_document(embedded.pk, organisation.pk, space().pk)
        make_document(organisation, owner)  # uploaded, not yet read
        other_versions = PassageGeneration("0", "0")
        stale = make_document(organisation, owner)
        make_passage(stale, generation=other_versions)
        stale.mark_ready(other_versions)
        target = space()

        assert defer_document_embedding() == 1
        assert defer_document_embedding() == 0

    [job] = queued_jobs(EMBED_DOCUMENT_TASK)
    assert job.args == {
        "document_id": waiting.pk,
        "organisation_id": organisation.pk,
        "space_id": target.pk,
    }


@pytest.mark.django_db
def test_the_sweep_defers_nothing_without_an_active_embed_profile() -> None:
    organisation_with_document(2)

    assert defer_document_embedding() == 0
    assert not EmbeddingSpace.objects.exists()


@pytest.mark.usefixtures("committed_db")
def test_the_worker_embeds_every_ready_document_the_sweep_finds() -> None:
    with use_fake_models():
        organisation, _ = organisation_with_document(BATCH_SIZE + 1)
        app.configure_task("matching.sweep_embeddings", allow_unknown=False).defer(timestamp=0)

        run_queued_jobs()
        run_queued_jobs()

        assert len(vectors_in(space(), organisation)) == BATCH_SIZE + 1
        assert progress_of(organisation, space()).complete is True


@pytest.mark.django_db
def test_the_catalogue_is_embedded_as_queries_from_its_verbatim_text_once() -> None:
    with use_fake_models():
        activate_new_embed_profile(query_prefix="query: ", passage_prefix="passage: ")
        version = import_catalogue().catalogue_version
        target = space()

        stored = embed_catalogue(version.pk, target.pk)

        assert embed_catalogue(version.pk, target.pk) == 0
    rows = {(row.record_type, row.record_id): row for row in CatalogueEmbedding.objects.all()}
    records = catalogue_texts(version)
    assert stored == len(records) == len(rows)
    for key, text in records.items():
        assert list(rows[key].vector) == pytest.approx(HashEmbedder().embed([f"query: {text}"])[0])


def catalogue_texts(version: CatalogueVersion) -> dict[tuple[str, int], str]:
    """The verbatim text of each record of the version that has one, by (type, id)."""
    texts: dict[tuple[str, int], str] = {}
    for requirement in version.requirements.all():
        texts[(RecordType.REQUIREMENT, requirement.pk)] = requirement.text
        for example in requirement.evidence_examples.all():
            texts[(RecordType.EVIDENCE_EXAMPLE, example.pk)] = example.text
    for provision in NationalProvision.objects.filter(layer_version__catalogue_version=version):
        if provision.text:
            texts[(RecordType.NATIONAL_PROVISION, provision.pk)] = provision.text
    return texts


@pytest.mark.django_db
def test_a_record_with_an_unchanged_content_hash_is_not_embedded_again(tmp_path: Path) -> None:
    with use_fake_models() as fakes, pytest.MonkeyPatch.context() as monkeypatch:
        first = import_catalogue().catalogue_version
        embed_catalogue(first.pk, space().pk)
        root = minimal_copy(tmp_path)
        replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')
        second = import_catalogue(root).catalogue_version
        calls: list[int] = []
        embedding_calls(fakes, monkeypatch, calls.append)

        stored = embed_catalogue(second.pk, space().pk)

    assert calls == []
    assert stored == len(catalogue_texts(second))


def versions_that_normalise_alike(tmp_path: Path) -> list[CatalogueVersion]:
    """The minimal catalogue, and a version of it whose second requirement differs only in what
    normalisation removes: a soft hyphen inside a word."""
    first = import_catalogue().catalogue_version
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')
    replace_in(root, "requirements/art2.yaml", "a significant", "a signi\u00adficant")
    second = import_catalogue(root).catalogue_version
    texts, hashes = (
        [
            getattr(version.requirements.get(key="example:art2"), field)
            for version in (first, second)
        ]
        for field in ("text", "content_hash")
    )
    assert texts[0] != texts[1]
    assert hashes[0] == hashes[1]
    return [first, second]


@pytest.mark.django_db
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_records_that_normalise_alike_have_equal_vectors_whichever_is_embedded_first(
    tmp_path: Path, order: tuple[int, int]
) -> None:
    with use_fake_models():
        versions = versions_that_normalise_alike(tmp_path)
        for index in order:
            embed_catalogue(versions[index].pk, space().pk)

    vectors = catalogue_vectors()
    expected = HashEmbedder().embed(
        ["report a significant incident to the competent authority without undue delay"]
    )[0]
    for version in versions:
        record = version.requirements.get(key="example:art2")
        assert vectors[(RecordType.REQUIREMENT, record.pk)] == pytest.approx(expected)


@pytest.mark.django_db
def test_a_passage_is_embedded_as_the_normalised_text_its_hash_covers() -> None:
    with use_fake_models():
        organisation = make_organisation()
        document = make_document(organisation, make_member(organisation, Role.OWNER))
        passage = make_passage(document, 0, "Back\u00adups are\n tested.")
        document.mark_ready(current_generation(document))

        embed_document(document.pk, organisation.pk, space().pk)

        vectors = vectors_in(space(), organisation)
    assert vectors[passage.pk] == pytest.approx(HashEmbedder().embed(["Backups are tested."])[0])


@pytest.mark.django_db
def test_a_fixed_set_of_parts_keeps_its_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fingerprint that changes for the same parts gives a new space, so that every document of
    every organisation is embedded again."""
    versions = {"text/markdown": "2", "application/pdf": "3"}
    monkeypatch.setattr(spaces, "CHUNKER_VERSION", "7")
    monkeypatch.setattr(spaces, "parser_versions", lambda: versions)
    with use_fake_models():
        activate_new_embed_profile(
            public_id=UUID("00000000-0000-4000-8000-000000000001"),
            model_name="модел-é",
            dimensions=384,
            query_prefix="query: ",
            passage_prefix="passage: ",
            max_input_chars=4000,
        )

        fingerprint = space().fingerprint

    assert fingerprint == "085b3122c35f1c9790a1571982992c2ba454ddbeab5aadf2093b58bb0f68c142"


def space_of_an_earlier_text_rule() -> EmbeddingSpace:
    """The space the active profile had before the present rule for the text sent to the model."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(spaces, "TEXT_RULE", "as_stored")
        return space()


@pytest.mark.django_db
def test_a_space_of_an_earlier_text_rule_is_not_current_and_takes_no_new_vector() -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(2)
        version = import_catalogue().catalogue_version
        earlier = space_of_an_earlier_text_rule()

        assert space().pk != earlier.pk
        with pytest.raises(EmbeddingSpaceClosedError):
            embed_document(document.pk, organisation.pk, earlier.pk)
        with pytest.raises(EmbeddingSpaceClosedError):
            embed_catalogue(version.pk, earlier.pk)

    assert vectors_in(earlier, organisation) == {}
    assert catalogue_vectors() == {}


@pytest.mark.django_db
def test_embedding_state_is_rebuilt_by_deleting_the_rows_and_running_the_jobs_again(
    tmp_path: Path,
) -> None:
    with use_fake_models():
        organisation, document = organisation_with_document(BATCH_SIZE + 2)
        versions = versions_that_normalise_alike(tmp_path)
        target = space()
        embed_document(document.pk, organisation.pk, target.pk)
        for version in versions:
            embed_catalogue(version.pk, target.pk)
        passages_before = vectors_in(target, organisation)
        catalogue_before = catalogue_vectors()

        PassageEmbedding.objects.for_organisation(organisation).delete()
        CatalogueEmbedding.objects.all().delete()
        embed_document(document.pk, organisation.pk, target.pk)
        for version in reversed(versions):
            embed_catalogue(version.pk, target.pk)

        assert vectors_in(target, organisation) == passages_before
        assert catalogue_vectors() == catalogue_before


def catalogue_vectors() -> dict[tuple[str, int], list[float]]:
    return {
        (row.record_type, row.record_id): list(row.vector)
        for row in CatalogueEmbedding.objects.all()
    }


def test_no_module_of_documents_names_a_matching_task() -> None:
    """Embedding is started by the sweep in matching; documents never starts it."""
    matching_tasks = {name for name in app.tasks if name.startswith("matching.")}
    assert matching_tasks, "no matching task registered: the check checks nothing"

    offences = [
        f"{path.relative_to(REPOSITORY_ROOT)}: {name}"
        for path in sorted((REPOSITORY_ROOT / "src" / "kanon" / "documents").rglob("*.py"))
        for name in names_of_matching(ast.parse(path.read_text(encoding="utf-8")), matching_tasks)
    ]

    assert offences == []


def names_of_matching(tree: ast.Module, task_names: set[str]) -> list[str]:
    """Each import of `kanon.matching` in the tree, and each string naming a matching task."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names if alias.name.startswith("kanon.matching")]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kanon.matching"):
            found.append(node.module or "")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += [name for name in task_names if name in node.value]
    return found


def test_the_check_for_matching_names_finds_an_import_and_a_task_name() -> None:
    tree = ast.parse(
        "import kanon.matching.tasks\n"
        "from kanon.matching.services import embed\n"
        "app.configure_task('matching.embed_document')\n"
    )

    assert names_of_matching(tree, {"matching.embed_document"}) == [
        "kanon.matching.tasks",
        "kanon.matching.services",
        "matching.embed_document",
    ]
