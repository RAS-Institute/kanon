"""A published version never changes: the models refuse, and so does the database."""

from collections.abc import Callable
from pathlib import Path

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

import kanon.catalogue
from kanon.accounts.errors import AppendOnlyError
from kanon.catalogue.errors import PublishedRecordError
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    Source,
    ValidationDecision,
    Verdict,
    VersionState,
    VersionUpload,
)
from kanon.catalogue.selectors import version_summary
from kanon.catalogue.services.import_bundle import ImportResult
from kanon.catalogue.services.publish import publish
from tests.factories import import_catalogue, make_validation_decision, make_validator
from tests.kanon_catalogue.fixture_bundle import (
    layer_version_copy,
    minimal_copy,
    replace_in,
    without_layers,
)
from tests.migrations import migrate, migrate_to_latest


def published_catalogue() -> ImportResult:
    """The minimal bundle with its catalogue version and its layer version both published."""
    result = import_catalogue()
    for version in (result.catalogue_version, result.layers[0].layer_version):
        unvalidated = version_summary(version).unvalidated
        publish(version, make_validator(), acknowledge_unvalidated=unvalidated)
    return result


# One published row of each record table. A queryset `update()` or `delete()` runs SQL without
# calling the model's `save()` or `delete()`, so only the database's triggers stand in its way.
PUBLISHED_ROWS: dict[
    str, Callable[[], Requirement | EvidenceExample | NationalProvision | Source]
] = {
    "requirement": lambda: Requirement.objects.get(key="example:art1"),
    "evidence_example": lambda: EvidenceExample.objects.get(key="example:art1:ev-001"),
    "national_provision": lambda: NationalProvision.objects.get(key="xx:art2:none-found"),
    "source": lambda: Source.objects.get(key="example-act"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", PUBLISHED_ROWS)
def test_the_database_refuses_an_update_of_a_published_record(kind: str) -> None:
    published_catalogue()
    row = PUBLISHED_ROWS[kind]()
    rows = type(row)._default_manager.filter(pk=row.pk)

    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        rows.update(key="rewritten")

    assert rows.get().key == row.key


# Plain SQL, because a queryset `delete()` of a requirement or a source stops in Django, at the
# provisions that restrict it, before the database is asked.
DELETES = {
    "requirement": "DELETE FROM catalogue_requirement WHERE id = %s",
    "evidence_example": "DELETE FROM catalogue_evidenceexample WHERE id = %s",
    "national_provision": "DELETE FROM catalogue_nationalprovision WHERE id = %s",
    "source": "DELETE FROM catalogue_source WHERE id = %s",
}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", PUBLISHED_ROWS)
def test_the_database_refuses_a_delete_of_a_published_record(kind: str) -> None:
    published_catalogue()
    row = PUBLISHED_ROWS[kind]()
    rows = type(row)._default_manager.filter(pk=row.pk)

    with (
        pytest.raises(DatabaseError, match="immutable"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(DELETES[kind], [row.pk])

    assert rows.exists()


@pytest.mark.django_db
def test_a_queryset_update_of_a_published_record_is_refused_by_the_database() -> None:
    published_catalogue()

    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        Requirement.objects.filter(key="example:art1").update(text="paraphrased")

    assert Requirement.objects.get(key="example:art1").text.startswith("Each entity shall")


@pytest.mark.django_db
def test_the_database_refuses_a_new_record_in_a_published_version() -> None:
    result = published_catalogue()
    requirement = Requirement.objects.get(key="example:art1")

    with (
        pytest.raises(DatabaseError, match="immutable"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO catalogue_evidenceexample (requirement_id, key, text, language, "
            "source_id, source_locator, guidance_section, applicability, content_hash, position) "
            "VALUES (%s, 'example:art1:ev-002', 'added', 'en', %s, 's', 'g', 'indicative', "
            "'0', 1)",
            [requirement.pk, requirement.source_id],
        )

    assert (
        EvidenceExample.objects.filter(
            requirement__catalogue_version=result.catalogue_version
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_the_model_refuses_to_save_a_published_record() -> None:
    published_catalogue()
    requirement = Requirement.objects.get(key="example:art1")
    requirement.text = "paraphrased"

    with pytest.raises(PublishedRecordError):
        requirement.save()

    assert Requirement.objects.get(pk=requirement.pk).text.startswith("Each entity shall")


@pytest.mark.django_db
def test_the_model_refuses_to_delete_a_published_record() -> None:
    published_catalogue()
    provision = NationalProvision.objects.get(key="xx:example-law:s5")

    with pytest.raises(PublishedRecordError):
        provision.delete()

    assert NationalProvision.objects.filter(pk=provision.pk).exists()


@pytest.mark.django_db
def test_records_of_a_draft_can_still_change() -> None:
    import_catalogue()

    Requirement.objects.filter(key="example:art1").update(title="Changed")

    assert Requirement.objects.get(key="example:art1").title == "Changed"


@pytest.mark.django_db
def test_a_published_version_cannot_be_deleted_or_rehashed() -> None:
    version = published_catalogue().catalogue_version

    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        CatalogueVersion.objects.filter(pk=version.pk).update(bundle_hash="0" * 64)
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        NationalLayerVersion.objects.all().delete()

    assert CatalogueVersion.objects.get(pk=version.pk).bundle_hash == version.bundle_hash
    assert NationalLayerVersion.objects.count() == 1


@pytest.mark.django_db
def test_a_published_version_can_only_move_to_withdrawn() -> None:
    version = published_catalogue().catalogue_version

    CatalogueVersion.objects.filter(pk=version.pk).update(state=VersionState.WITHDRAWN)

    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.WITHDRAWN
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        CatalogueVersion.objects.filter(pk=version.pk).update(state=VersionState.DRAFT)


@pytest.mark.django_db
def test_a_withdrawn_version_accepts_no_change_at_all() -> None:
    version = published_catalogue().catalogue_version
    rows = CatalogueVersion.objects.filter(pk=version.pk)
    rows.update(state=VersionState.WITHDRAWN)

    for change in ({"state": VersionState.WITHDRAWN}, {"state": VersionState.PUBLISHED}):
        with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
            rows.update(**change)

    assert rows.get().state == VersionState.WITHDRAWN


@pytest.mark.django_db
def test_withdrawal_that_changes_anything_else_is_refused() -> None:
    layer = published_catalogue().layers[0].layer_version
    rows = NationalLayerVersion.objects.filter(pk=layer.pk)

    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        rows.update(state=VersionState.WITHDRAWN, bundle_hash="0" * 64)

    assert rows.get().state == VersionState.PUBLISHED


@pytest.mark.django_db
def test_the_database_refuses_a_second_published_layer_of_one_member_state(
    tmp_path: Path,
) -> None:
    published_catalogue()
    corrected = import_catalogue(layer_version_copy(tmp_path, "0.2")).layers[0].layer_version
    rows = NationalLayerVersion.objects.filter(pk=corrected.pk)

    with pytest.raises(IntegrityError, match="catalogue_layer_one_published"), transaction.atomic():
        rows.update(
            state=VersionState.PUBLISHED,
            published_by=make_validator(),
            published_at=timezone.now(),
        )

    assert rows.get().state == VersionState.DRAFT


@pytest.mark.django_db
def test_a_published_version_needs_its_publisher_and_time() -> None:
    version = import_catalogue().catalogue_version

    with pytest.raises(IntegrityError, match="published_has_publisher"), transaction.atomic():
        CatalogueVersion.objects.filter(pk=version.pk).update(
            state=VersionState.PUBLISHED, published_at=timezone.now()
        )


@pytest.mark.django_db
def test_a_none_found_provision_cannot_carry_text() -> None:
    import_catalogue()

    with pytest.raises(IntegrityError, match="text_matches_relation"), transaction.atomic():
        NationalProvision.objects.filter(key="xx:art2:none-found").update(text="invented")


@pytest.mark.django_db
def test_a_validation_decision_is_never_changed_or_deleted() -> None:
    import_catalogue()
    decision = make_validation_decision(
        Requirement.objects.get(key="example:art1"), Verdict.ACCEPTED
    )

    decision.verdict = Verdict.REJECTED
    with pytest.raises(AppendOnlyError):
        decision.save()
    with pytest.raises(AppendOnlyError):
        decision.delete()
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        ValidationDecision.objects.filter(pk=decision.pk).update(verdict=Verdict.REJECTED)
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        ValidationDecision.objects.filter(pk=decision.pk).delete()

    assert ValidationDecision.objects.get(pk=decision.pk).verdict == Verdict.ACCEPTED


@pytest.mark.django_db
def test_the_trigger_migration_reverses_and_reapplies() -> None:
    executor = MigrationExecutor(connection)

    executor.migrate([("catalogue", "0001_initial")])
    without = catalogue_triggers()
    executor.loader.build_graph()
    executor.migrate([("catalogue", "0002_immutability_triggers")])

    assert without == set()
    assert len(catalogue_triggers()) == 7


def catalogue_triggers() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'catalogue_%%'"
        )
        return {name for (name,) in cursor.fetchall()}


@pytest.mark.django_db
def test_the_database_refuses_a_none_found_provision_without_a_note() -> None:
    import_catalogue()

    with pytest.raises(IntegrityError, match="none_found_has_note"), transaction.atomic():
        NationalProvision.objects.filter(key="xx:art2:none-found").update(note="")


@pytest.mark.django_db
def test_the_database_refuses_an_unknown_summary_origin() -> None:
    import_catalogue()

    with pytest.raises(IntegrityError, match="summary_origin_valid"), transaction.atomic():
        NationalProvision.objects.filter(key="xx:example-law:s5").update(summary_origin="bogus")


@pytest.mark.django_db
def test_an_upload_record_is_never_changed() -> None:
    upload = import_catalogue().catalogue_version.uploads.get()

    upload.bundle_hash = "0" * 64
    with pytest.raises(AppendOnlyError):
        upload.save()
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        VersionUpload.objects.filter(pk=upload.pk).update(bundle_hash="0" * 64)


@pytest.mark.django_db
def test_the_model_refuses_to_delete_an_upload_record() -> None:
    upload = import_catalogue().catalogue_version.uploads.get()

    with pytest.raises(AppendOnlyError):
        upload.delete()

    assert VersionUpload.objects.filter(pk=upload.pk).exists()


# The upload trigger is deferred to the commit, so these tests commit their writes.


@pytest.mark.usefixtures("committed_db")
def test_the_database_refuses_at_commit_to_delete_uploads_whose_version_stays() -> None:
    version = import_catalogue().catalogue_version

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        VersionUpload.objects.filter(catalogue_version=version).delete()

    assert version.uploads.count() == 1


@pytest.mark.usefixtures("committed_db")
def test_the_database_refuses_at_commit_to_delete_the_uploads_of_a_layer(tmp_path: Path) -> None:
    layer = import_catalogue().layers[0].layer_version
    import_catalogue(without_layers(tmp_path))
    assert not NationalLayerVersion.objects.exists()

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        VersionUpload.objects.filter(layer_version_id=layer.pk).delete()

    assert VersionUpload.objects.filter(layer_version_id=layer.pk).count() == 1


@pytest.mark.usefixtures("committed_db")
def test_the_uploads_of_a_removed_draft_layer_stay(tmp_path: Path) -> None:
    import_catalogue()
    root = minimal_copy(tmp_path)
    replace_in(root, "national/xx/layer.yaml", 'version: "0.1"', 'version: "0.2"')
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')

    # Replacing the draft catalogue removes its layer 0.1, which the bundle no longer holds.
    import_catalogue(root)

    assert list(NationalLayerVersion.objects.values_list("version", flat=True)) == ["0.2"]
    uploads = VersionUpload.objects.filter(layer_version_id__isnull=False)
    assert list(uploads.values_list("layer_label", flat=True)) == ["0.1", "0.2"]


@pytest.mark.django_db
def test_the_withdrawal_migration_reverses_and_reapplies() -> None:
    executor = MigrationExecutor(connection)

    executor.migrate([("catalogue", "0004_source_hash_uploads_catalogue_file")])
    without = catalogue_triggers(), layer_constraints(), version_guard_source()
    executor.loader.build_graph()
    executor.migrate([("catalogue", "0005_withdrawal_one_published_layer")])

    trigger = "catalogue_versionupload_deleted_with_version"
    published_only = "OLD.state = 'published'"
    assert trigger not in without[0]
    assert "catalogue_layer_one_published" not in without[1]
    assert published_only not in without[2]
    assert trigger in catalogue_triggers()
    assert "catalogue_layer_one_published" in layer_constraints()
    assert published_only in version_guard_source()


@pytest.mark.usefixtures("latest_migrations_after")
def test_the_layer_uploads_migration_names_stored_uploads_and_reverses(tmp_path: Path) -> None:
    import_catalogue()
    removed = NationalLayerVersion.objects.get().pk
    import_catalogue(without_layers(tmp_path))
    kept = import_catalogue().layers[0].layer_version

    # Going back drops the uploads of the removed layer, which the foreign key cannot hold; going
    # forward again names those of the layer that is there.
    migrate(("catalogue", "0005_withdrawal_one_published_layer"))
    migrate_to_latest()

    uploads = VersionUpload.objects.filter(layer_version_id__isnull=False)
    assert removed != kept.pk
    assert [
        (row.layer_version_id, row.layer_framework, row.layer_member_state, row.layer_label)
        for row in uploads
    ] == [(kept.pk, "example", "XX", "0.1")]
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        uploads.update(layer_label="0.2")
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        uploads.delete()


def version_guard_source() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT prosrc FROM pg_proc WHERE proname = 'catalogue_version_guard'")
        [(source,)] = cursor.fetchall()
        return str(source)


def layer_constraints() -> set[str]:
    with connection.cursor() as cursor:
        return set(
            connection.introspection.get_constraints(cursor, "catalogue_nationallayerversion")
        )


def test_no_catalogue_migration_imports_application_code() -> None:
    # A migration that imports live code breaks when that code is renamed or moved.
    migrations = Path(kanon.catalogue.__file__).parent / "migrations"
    for migration in sorted(migrations.glob("0*.py")):
        source = migration.read_text(encoding="utf-8")
        assert "kanon_catalogue" not in source, migration.name
        assert "import kanon" not in source and "from kanon" not in source, migration.name
