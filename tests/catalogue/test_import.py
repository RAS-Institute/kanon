"""Importing a catalogue bundle: created, unchanged, replaced as a draft, refused once published."""

import dataclasses
from pathlib import Path

import pytest
from django.db import models

from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.errors import (
    BundleRejectedError,
    PublishedVersionReusedError,
    StaffRequiredError,
)
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    Source,
    ValidationDecision,
    ValidationState,
    Verdict,
    VersionState,
    VersionUpload,
)
from kanon.catalogue.selectors import validated_records, validation_state, version_summary
from kanon.catalogue.services.import_bundle import import_archive, import_bundle
from kanon.catalogue.services.publish import publish
from kanon_catalogue.hashing import bundle_hash, layer_hashes
from kanon_catalogue.loader import load_bundle
from kanon_catalogue.wire import Outcome
from tests.factories import (
    import_catalogue,
    make_user,
    make_validation_decision,
    make_validator,
)
from tests.kanon_catalogue.fixture_bundle import MINIMAL, add_layer_yy, minimal_copy, replace_in
from tests.kanon_catalogue.test_hashing import ART1_RESTYLED

CATALOGUE_MODELS: tuple[type[models.Model], ...] = (
    CatalogueVersion,
    NationalLayerVersion,
    Source,
    Requirement,
    EvidenceExample,
    NationalProvision,
    ValidationDecision,
    VersionUpload,
    AuditEvent,
)


def database_state() -> dict[str, list[dict[str, object]]]:
    """Every row of the catalogue tables and of the audit log, column by column."""
    return {
        model._meta.label: list(model._default_manager.order_by("pk").values())
        for model in CATALOGUE_MODELS
    }


def publish_all(version: CatalogueVersion | NationalLayerVersion) -> None:
    publish(version, make_validator(), acknowledge_unvalidated=version_summary(version).unvalidated)


def changed_title(tmp_path: Path) -> Path:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')
    return root


@pytest.mark.django_db
def test_import_stores_every_record_of_the_bundle_as_a_draft() -> None:
    bundle = load_bundle(MINIMAL)

    result = import_bundle(bundle, make_user(is_staff=True))

    version = result.catalogue_version
    assert (result.outcome, version.state) == (Outcome.CREATED, VersionState.DRAFT)
    assert (version.framework, version.version, version.bundle_hash) == (
        "example",
        "0.1",
        bundle_hash(bundle),
    )
    assert list(version.requirements.values_list("key", flat=True)) == [
        "example:art1",
        "example:art2",
    ]
    assert list(
        EvidenceExample.objects.filter(requirement__catalogue_version=version).values_list(
            "key", flat=True
        )
    ) == ["example:art1:ev-001"]
    assert sorted(version.sources.values_list("key", flat=True)) == [
        "example-act",
        "example-guidance",
    ]
    [layer] = result.layers
    assert layer.outcome is Outcome.CREATED
    assert (layer.layer_version.member_state, layer.layer_version.bundle_hash) == (
        "XX",
        layer_hashes(bundle)["XX"],
    )
    assert list(layer.layer_version.sources.values_list("key", flat=True)) == ["xx-example-law"]


@pytest.mark.django_db
def test_import_stores_quotations_verbatim_and_a_none_found_provision_without_text() -> None:
    result = import_catalogue()

    requirement = Requirement.objects.get(key="example:art2")
    assert requirement.text == (
        "report a significant incident to the competent authority without undue delay"
    )
    assert (requirement.source.key, requirement.source_locator) == ("example-act", "Article 2")
    provisions = {
        provision.key: provision
        for provision in NationalProvision.objects.filter(
            layer_version=result.layers[0].layer_version
        )
    }
    implementing = provisions["xx:example-law:s5"]
    assert (implementing.source and implementing.source.key) == "xx-example-law"
    assert (implementing.summary_origin, implementing.requirement.key) == ("human", "example:art1")
    none_found = provisions["xx:art2:none-found"]
    assert (none_found.relation, none_found.text, none_found.source) == ("none_found", "", None)
    assert none_found.note.startswith("Searched the whole text")


@pytest.mark.django_db
def test_importing_the_same_bundle_twice_changes_nothing_on_the_second_run() -> None:
    uploader = make_user(is_staff=True)
    import_catalogue(uploaded_by=uploader)
    before = database_state()

    result = import_catalogue(uploaded_by=make_user(is_staff=True))

    assert database_state() == before
    assert result.outcome is Outcome.UNCHANGED
    assert [layer.outcome for layer in result.layers] == [Outcome.UNCHANGED]


@pytest.mark.django_db
def test_import_records_an_audit_event_for_the_catalogue_and_each_layer() -> None:
    uploader = make_user(is_staff=True)

    result = import_catalogue(uploaded_by=uploader)

    events = list(AuditEvent.objects.filter(actor=uploader).order_by("id"))
    assert [event.action for event in events] == [
        actions.CATALOGUE_VERSION_IMPORTED,
        actions.NATIONAL_LAYER_VERSION_IMPORTED,
    ]
    assert events[0].data == {
        "framework": "example",
        "version": "0.1",
        "hash": result.catalogue_version.bundle_hash,
    }


@pytest.mark.django_db
def test_reimport_of_a_changed_draft_keeps_decisions_on_unchanged_records_only(
    tmp_path: Path,
) -> None:
    first = import_catalogue()
    unchanged = Requirement.objects.get(key="example:art1")
    changed = Requirement.objects.get(key="example:art2")
    make_validation_decision(unchanged, Verdict.ACCEPTED)
    old_decision = make_validation_decision(changed, Verdict.ACCEPTED)

    second = import_catalogue(changed_title(tmp_path))

    assert second.outcome is Outcome.REPLACED
    assert second.catalogue_version.pk == first.catalogue_version.pk
    assert second.catalogue_version.bundle_hash != first.catalogue_version.bundle_hash
    unchanged_now = Requirement.objects.get(pk=unchanged.pk)
    changed_now = Requirement.objects.get(pk=changed.pk)
    assert changed_now.title == "Reporting incidents"
    assert validation_state(unchanged_now) is ValidationState.ACCEPTED
    assert validation_state(changed_now) is ValidationState.UNVALIDATED
    assert ValidationDecision.objects.filter(pk=old_decision.pk).exists()


@pytest.mark.django_db
def test_reimport_of_a_changed_draft_removes_records_no_longer_in_the_bundle(
    tmp_path: Path,
) -> None:
    import_catalogue()
    root = minimal_copy(tmp_path)
    (root / "requirements/art2.yaml").unlink()
    (root / "national/xx/provisions/art2.yaml").unlink()

    result = import_catalogue(root)

    version = result.catalogue_version
    assert list(version.requirements.values_list("key", flat=True)) == ["example:art1"]
    assert list(
        NationalProvision.objects.filter(layer_version__catalogue_version=version).values_list(
            "key", flat=True
        )
    ) == ["xx:example-law:s5"]


@pytest.mark.django_db
def test_replacing_a_draft_replaces_its_layers_and_removes_those_not_in_the_bundle(
    tmp_path: Path,
) -> None:
    with_yy = minimal_copy(tmp_path / "with-yy")
    add_layer_yy(with_yy)
    import_catalogue(with_yy)

    result = import_catalogue(changed_title(tmp_path / "without-yy"))

    assert [(layer.layer_version.member_state, layer.outcome) for layer in result.layers] == [
        ("XX", Outcome.REPLACED)
    ]
    assert list(NationalLayerVersion.objects.values_list("member_state", flat=True)) == ["XX"]
    assert AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_REMOVED).count() == 1


@pytest.mark.django_db
def test_a_published_version_refuses_reimport_with_different_content(tmp_path: Path) -> None:
    version = import_catalogue().catalogue_version
    publish_all(version)
    before = database_state()

    with pytest.raises(PublishedVersionReusedError, match="new version number"):
        import_catalogue(changed_title(tmp_path))

    assert database_state() == before


@pytest.mark.django_db
def test_a_published_catalogue_takes_a_new_layer_version_of_its_own(tmp_path: Path) -> None:
    first = import_catalogue()
    publish_all(first.catalogue_version)
    root = minimal_copy(tmp_path)
    replace_in(root, "national/xx/layer.yaml", 'version: "0.1"', 'version: "0.2"')

    result = import_catalogue(root)

    assert result.outcome is Outcome.UNCHANGED
    [layer] = result.layers
    assert (layer.outcome, layer.layer_version.version) == (Outcome.CREATED, "0.2")
    assert NationalLayerVersion.objects.filter(member_state="XX").count() == 2


@pytest.mark.django_db
def test_a_published_layer_refuses_reimport_with_different_content(tmp_path: Path) -> None:
    first = import_catalogue()
    publish_all(first.catalogue_version)
    publish_all(first.layers[0].layer_version)
    root = minimal_copy(tmp_path)
    replace_in(root, "national/xx/provisions/art2.yaml", "Searched the whole", "Searched all the")

    with pytest.raises(PublishedVersionReusedError, match=r"XX 0\.1"):
        import_catalogue(root)


@pytest.mark.django_db
def test_the_server_refuses_a_quotation_its_source_does_not_contain(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", "without undue delay", "as soon as possible")

    with pytest.raises(BundleRejectedError) as refused:
        import_catalogue(root)

    [problem] = refused.value.problems
    assert (problem.file, problem.pointer) == ("requirements/art2.yaml", "/text/verbatim")
    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
def test_the_server_checks_the_bundle_files_not_the_object_it_is_given() -> None:
    bundle = load_bundle(MINIMAL)
    tampered = dataclasses.replace(
        bundle,
        files={name: data for name, data in bundle.files.items() if "snapshots/" not in name},
    )

    with pytest.raises(BundleRejectedError):
        import_bundle(tampered, make_user(is_staff=True))

    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(("is_staff", "is_active"), [(False, True), (True, False)])
def test_only_active_staff_can_import_a_bundle(*, is_staff: bool, is_active: bool) -> None:
    with pytest.raises(StaffRequiredError):
        import_bundle(load_bundle(MINIMAL), make_user(is_staff=is_staff, is_active=is_active))

    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
def test_an_archive_from_a_user_who_is_not_staff_is_refused_before_it_is_read() -> None:
    with pytest.raises(StaffRequiredError):
        import_archive(b"not even an archive", make_user())

    assert not CatalogueVersion.objects.exists()


def stored_rows(version: CatalogueVersion) -> list[tuple[object, ...]]:
    """What the server holds of a version, as rows of (key, position, title, text)."""
    layers = NationalLayerVersion.objects.filter(catalogue_version=version)
    return [
        *Requirement.objects.filter(catalogue_version=version)
        .order_by("key")
        .values_list("key", "position", "title", "text"),
        *EvidenceExample.objects.filter(requirement__catalogue_version=version)
        .order_by("key")
        .values_list("key", "position", "text"),
        *NationalProvision.objects.filter(layer_version__in=layers)
        .order_by("key")
        .values_list("key", "position", "text", "requirement__key"),
    ]


def remove_draft(version: CatalogueVersion) -> None:
    """Delete a draft version and its layers, as if the server had never imported it."""
    NationalLayerVersion.objects.filter(catalogue_version=version).delete()
    version.delete()


def restyled(tmp_path: Path) -> Path:
    """The minimal bundle with art1.yaml's keys reordered and restyled: the same hash."""
    root = minimal_copy(tmp_path)
    (root / "requirements/art1.yaml").write_text(ART1_RESTYLED, encoding="utf-8")
    return root


def reordered_and_reflowed(tmp_path: Path) -> Path:
    """The minimal bundle with art1 moved after art2 and its title reflowed: a new hash, the
    same content hashes."""
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art1.yaml", '"Inventory of systems"', '"Inventory   of systems"')
    (root / "requirements/art1.yaml").rename(root / "requirements/zz-art1.yaml")
    return root


@pytest.mark.django_db
def test_bundles_with_one_hash_leave_the_same_rows_whatever_was_imported_before(
    tmp_path: Path,
) -> None:
    other = restyled(tmp_path)
    assert bundle_hash(load_bundle(other)) == bundle_hash(load_bundle(MINIMAL))
    first = import_catalogue().catalogue_version
    import_catalogue(other)
    after_history = stored_rows(first)
    remove_draft(first)

    alone = import_catalogue(other).catalogue_version

    assert stored_rows(alone) == after_history


@pytest.mark.django_db
def test_a_reordered_or_reflowed_bundle_replaces_the_draft_with_its_own_rows(
    tmp_path: Path,
) -> None:
    other = reordered_and_reflowed(tmp_path)
    first = import_catalogue().catalogue_version
    result = import_catalogue(other)
    after_history = stored_rows(first)
    remove_draft(first)

    alone = import_catalogue(other).catalogue_version

    assert result.outcome is Outcome.REPLACED
    assert stored_rows(alone) == after_history
    assert ("example:art1", 1, "Inventory   of systems", after_history[0][3]) == after_history[0]


@pytest.mark.django_db
def test_provisions_are_ordered_by_their_requirements_position_not_its_row_id(
    tmp_path: Path,
) -> None:
    version = import_catalogue().catalogue_version
    import_catalogue(reordered_and_reflowed(tmp_path))  # art1 keeps its row and id, at 1
    layer = NationalLayerVersion.objects.get(catalogue_version=version)

    expected = ["xx:art2:none-found", "xx:example-law:s5"]
    assert [p.key for p in NationalProvision.objects.filter(layer_version=layer)] == expected
    assert [record.key for record in validated_records(layer)] == expected


@pytest.mark.django_db
def test_the_catalogue_files_fields_are_stored_with_the_version(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    note = "Examples marked as_published apply to the entities of the example act."
    replace_in(
        root,
        "catalogue.yaml",
        'base_act: "EXAMPLE-ACT-1"',
        f'base_act: "EXAMPLE-ACT-1"\napplicability_note: "{note}"',
    )

    version = import_catalogue(root).catalogue_version

    assert (version.title, version.base_act, version.applicability_note) == (
        "Example framework (invented for tests)",
        "EXAMPLE-ACT-1",
        note,
    )


@pytest.mark.django_db
def test_a_changed_applicability_note_replaces_the_draft(tmp_path: Path) -> None:
    import_catalogue()
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "catalogue.yaml",
        'base_act: "EXAMPLE-ACT-1"',
        'base_act: "EXAMPLE-ACT-1"\napplicability_note: "Corrected."',
    )

    result = import_catalogue(root)

    assert result.outcome is Outcome.REPLACED
    assert CatalogueVersion.objects.get().applicability_note == "Corrected."


@pytest.mark.django_db
def test_each_upload_that_creates_or_replaces_a_version_is_recorded(tmp_path: Path) -> None:
    first, second = make_user(is_staff=True), make_user(is_staff=True)
    result = import_catalogue(uploaded_by=first)
    import_catalogue(changed_title(tmp_path), second)
    import_catalogue(changed_title(tmp_path / "again"), first)  # unchanged: nothing recorded

    version, layer = result.catalogue_version, result.layers[0].layer_version
    uploads = VersionUpload.objects.filter(catalogue_version=version)
    assert [upload.uploaded_by for upload in uploads] == [first, second]
    layer_uploads = VersionUpload.objects.filter(layer_version=layer)
    assert [upload.uploaded_by for upload in layer_uploads] == [first, second]


def moved_requirement(tmp_path: Path, version: str) -> Path:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art1.yaml", 'locator: {article: "1"}', 'locator: {article: "9"}')
    replace_in(root, "catalogue.yaml", 'version: "0.1"', f'version: "{version}"')
    return root


@pytest.mark.django_db
@pytest.mark.parametrize("version", ["0.2", "0.1"], ids=["new-version", "replaced-draft"])
def test_a_requirement_key_moved_to_another_locator_is_refused(
    tmp_path: Path, version: str
) -> None:
    import_catalogue()
    before = database_state()

    with pytest.raises(BundleRejectedError) as refused:
        import_catalogue(moved_requirement(tmp_path, version))

    [problem] = refused.value.problems
    assert (problem.file, problem.pointer) == ("requirements/art1.yaml", "/locator")
    assert "'example:art1'" in problem.message
    assert '{"article": "1"}' in problem.message
    assert '{"article": "9"}' in problem.message
    assert database_state() == before


@pytest.mark.django_db
def test_a_provision_key_moved_to_another_locator_is_refused(tmp_path: Path) -> None:
    import_catalogue()
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "national/xx/provisions/art1.yaml",
        'locator: "Section 5"\n    relation',
        'locator: "Section 6"\n    relation',
    )
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')

    with pytest.raises(BundleRejectedError) as refused:
        import_catalogue(root)

    [problem] = refused.value.problems
    assert (problem.file, problem.pointer) == (
        "national/xx/provisions/art1.yaml",
        "/provisions/0/locator",
    )
    assert "'xx:example-law:s5'" in problem.message
    assert '"Section 5"' in problem.message and '"Section 6"' in problem.message


@pytest.mark.django_db
def test_a_key_that_keeps_its_locator_is_imported_into_a_new_version(tmp_path: Path) -> None:
    import_catalogue()
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')

    assert import_catalogue(root).outcome is Outcome.CREATED
