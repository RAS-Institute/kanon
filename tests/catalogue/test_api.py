"""The catalogue API: upload a packed bundle, read versions and their validation state."""

from pathlib import Path
from typing import Any

import pytest
from django.test import Client

from kanon.accounts.permissions import Scope
from kanon.catalogue import api as catalogue_api
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    ValidationDecision,
    Verdict,
    VersionState,
)
from kanon.catalogue.selectors import version_summary
from kanon.catalogue.services.publish import publish
from kanon.config.api import api
from kanon_catalogue.bundle import pack
from kanon_catalogue.hashing import bundle_hash
from kanon_catalogue.loader import MAX_NESTING, load_bundle
from tests.factories import (
    import_catalogue,
    make_api_token,
    make_user,
    make_validation_decision,
    make_validator,
)
from tests.kanon_catalogue.fixture_bundle import (
    MINIMAL,
    bundles_holding_a_null_character,
    minimal_copy,
    replace_in,
)

BUNDLES = "/api/v1/catalogue/bundles"
VERSIONS = "/api/v1/catalogue/versions"
EXAMPLE = f"{VERSIONS}/example/0.1"


def bearer_of(*scopes: Scope, is_staff: bool = True) -> dict[str, str]:
    issued = make_api_token(make_user(is_staff=is_staff), scopes)
    return {"Authorization": f"Bearer {issued.plaintext}"}


def upload(
    client: Client, archive: bytes, headers: dict[str, str], content_type: str = "application/gzip"
) -> tuple[int, Any]:
    """POST a packed bundle; return the status and the decoded body."""
    response = client.post(BUNDLES, archive, content_type=content_type, headers=headers)
    return response.status_code, response.json()


def get(client: Client, path: str, headers: dict[str, str]) -> tuple[int, Any]:
    response = client.get(path, headers=headers)
    return response.status_code, response.json()


def publish_all(version: CatalogueVersion | NationalLayerVersion) -> None:
    unvalidated = version_summary(version).unvalidated
    publish(version, make_validator(), acknowledge_unvalidated=unvalidated)


def broken_archive(tmp_path: Path, relative: str, old: str, new: str) -> bytes:
    root = minimal_copy(tmp_path)
    replace_in(root, relative, old, new)
    return pack(root)


# Upload


@pytest.mark.django_db
def test_upload_stores_the_bundle_as_a_draft_and_returns_its_counts(client: Client) -> None:
    status, body = upload(client, pack(MINIMAL), bearer_of(Scope.CATALOGUE_WRITE))

    assert status == 201
    assert (body["framework"], body["version"]) == ("example", "0.1")
    assert (body["outcome"], body["state"]) == ("created", "draft")
    assert body["bundle_hash"] == bundle_hash(load_bundle(MINIMAL))
    assert body["validation"] == {"unvalidated": 3, "accepted": 0, "rejected": 0}
    [layer] = body["national_layers"]
    assert (layer["member_state"], layer["outcome"], layer["state"]) == ("XX", "created", "draft")
    assert CatalogueVersion.objects.get().state == VersionState.DRAFT


@pytest.mark.django_db
def test_uploading_the_same_bundle_again_changes_nothing(client: Client) -> None:
    headers = bearer_of(Scope.CATALOGUE_WRITE)
    upload(client, pack(MINIMAL), headers)

    status, body = upload(client, pack(MINIMAL), headers)

    assert (status, body["outcome"]) == (200, "unchanged")
    assert body["national_layers"][0]["outcome"] == "unchanged"
    assert CatalogueVersion.objects.count() == 1


@pytest.mark.django_db
def test_upload_without_the_write_scope_is_403(client: Client) -> None:
    status, body = upload(client, pack(MINIMAL), bearer_of(Scope.CATALOGUE_READ))

    assert (status, body["error"]["code"]) == (403, "scope_required")
    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
def test_an_invalid_bundle_returns_every_problem_with_422(client: Client, tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art1.yaml", 'title: "Inventory', 'heading: "Inventory')
    replace_in(root, "requirements/art2.yaml", "language: en", "language: english")

    status, body = upload(client, pack(root), bearer_of(Scope.CATALOGUE_WRITE))

    assert (status, body["error"]["code"]) == (422, "bundle_invalid")
    located = {(problem["file"], problem["pointer"]) for problem in body["error"]["problems"]}
    assert located == {
        ("requirements/art1.yaml", "/heading"),
        ("requirements/art1.yaml", "/title"),
        ("requirements/art2.yaml", "/text/language"),
    }
    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
def test_a_bundle_holding_a_null_character_is_refused_with_422_naming_the_file(
    client: Client, tmp_path: Path
) -> None:
    # Before the check this answered 500: PostgreSQL refused the text.
    headers = bearer_of(Scope.CATALOGUE_WRITE)

    refused = [
        upload(client, pack(root), headers) for root in bundles_holding_a_null_character(tmp_path)
    ]

    assert [status for status, _ in refused] == [422, 422]
    files = [[problem["file"] for problem in body["error"]["problems"]] for _, body in refused]
    assert files == [["requirements/art2.yaml"], ["snapshots/example-guidance.txt"]]


@pytest.mark.django_db
def test_a_paraphrased_quotation_is_returned_with_its_file_and_key(
    client: Client, tmp_path: Path
) -> None:
    archive = broken_archive(
        tmp_path,
        "requirements/art1.yaml",
        "a register of systems with an owner named for each system",
        "a list of systems, each with an owner",
    )

    status, body = upload(client, archive, bearer_of(Scope.CATALOGUE_WRITE))

    assert status == 422
    [problem] = body["error"]["problems"]
    assert (problem["file"], problem["key"]) == ("requirements/art1.yaml", "example:art1:ev-001")
    assert problem["pointer"] == "/evidence_examples/0/text/verbatim"


@pytest.mark.django_db
def test_a_deeply_nested_bundle_file_is_refused_with_422_and_its_problem(
    client: Client, tmp_path: Path
) -> None:
    # Before the nesting bound this answered 500 after minutes of scanning.
    root = minimal_copy(tmp_path)
    depth = 200_000
    (root / "requirements/art1.yaml").write_text("key: " + "[" * depth + "]" * depth)

    status, body = upload(client, pack(root), bearer_of(Scope.CATALOGUE_WRITE))

    assert status == 422
    assert body["error"]["problems"] == [
        {
            "file": "requirements/art1.yaml",
            "pointer": "",
            "message": f"not valid YAML: collections may be nested at most {MAX_NESTING} deep",
            "key": None,
        }
    ]


@pytest.mark.django_db
def test_a_body_that_is_not_an_archive_is_refused_with_422(client: Client) -> None:
    status, body = upload(client, b"not a bundle", bearer_of(Scope.CATALOGUE_WRITE))

    assert (status, body["error"]["code"]) == (422, "bundle_invalid")
    assert "gzip" in body["error"]["problems"][0]["message"]


@pytest.mark.django_db
def test_a_body_of_another_media_type_is_refused_with_415(client: Client) -> None:
    status, body = upload(
        client, pack(MINIMAL), bearer_of(Scope.CATALOGUE_WRITE), content_type="application/json"
    )

    assert (status, body["error"]["code"]) == (415, "unsupported_media_type")


@pytest.mark.django_db
def test_a_body_over_the_size_limit_is_refused_with_413(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = pack(MINIMAL)
    monkeypatch.setattr(catalogue_api, "MAX_BUNDLE_BYTES", len(archive) - 1)

    status, body = upload(client, archive, bearer_of(Scope.CATALOGUE_WRITE))

    assert (status, body["error"]["code"]) == (413, "bundle_too_large")
    assert not CatalogueVersion.objects.exists()


@pytest.mark.django_db
def test_changed_content_under_a_published_version_is_refused_with_409(
    client: Client, tmp_path: Path
) -> None:
    publish_all(import_catalogue().catalogue_version)
    archive = broken_archive(
        tmp_path, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"'
    )

    status, body = upload(client, archive, bearer_of(Scope.CATALOGUE_WRITE))

    assert (status, body["error"]["code"]) == (409, "version_published")


# Reading versions


@pytest.mark.django_db
def test_staff_read_drafts_and_others_read_published_versions_only(client: Client) -> None:
    import_catalogue()

    _, staff_view = get(client, VERSIONS, bearer_of(Scope.CATALOGUE_READ))
    _, other_view = get(client, VERSIONS, bearer_of(Scope.CATALOGUE_READ, is_staff=False))
    missing, _ = get(client, EXAMPLE, bearer_of(Scope.CATALOGUE_READ, is_staff=False))

    assert [(item["framework"], item["state"]) for item in staff_view] == [("example", "draft")]
    assert other_view == []
    assert missing == 404


@pytest.mark.django_db
def test_a_published_version_is_readable_by_any_reader(client: Client) -> None:
    publish_all(import_catalogue().catalogue_version)

    status, body = get(client, EXAMPLE, bearer_of(Scope.CATALOGUE_READ, is_staff=False))

    assert (status, body["state"]) == (200, "published")
    assert body["validation"] == {"unvalidated": 3, "accepted": 0, "rejected": 0}
    # The layer is still a draft, and a draft is not shown to a reader who is not staff.
    assert body["national_layers"] == []


@pytest.mark.django_db
def test_reading_needs_the_read_scope(client: Client) -> None:
    import_catalogue()

    status, body = get(client, EXAMPLE, bearer_of(Scope.CATALOGUE_WRITE))

    assert (status, body["error"]["code"]) == (403, "scope_required")


@pytest.mark.django_db
def test_validation_lists_each_record_with_its_latest_decision(client: Client) -> None:
    version = import_catalogue().catalogue_version
    requirement = Requirement.objects.get(catalogue_version=version, key="example:art1")
    validator = make_validator()
    make_validation_decision(requirement, Verdict.ACCEPTED, validator)
    make_validation_decision(requirement, Verdict.REJECTED, validator, note="Wrong article.")

    status, body = get(client, f"{EXAMPLE}/validation", bearer_of(Scope.CATALOGUE_READ))

    assert status == 200
    assert body["validation"] == {"unvalidated": 2, "accepted": 0, "rejected": 1}
    by_key = {record["key"]: record for record in body["records"]}
    rejected = by_key["example:art1"]
    assert (rejected["state"], rejected["note"]) == ("rejected", "Wrong article.")
    assert rejected["validator"] == validator.email
    assert rejected["content_hash"] == requirement.content_hash
    assert rejected["decided_at"] is not None
    unvalidated = by_key["example:art2"]
    assert (unvalidated["state"], unvalidated["validator"]) == ("unvalidated", None)
    [layer] = body["national_layers"]
    assert {record["record_type"] for record in layer["records"]} == {"national_provision"}


@pytest.mark.django_db
def test_a_token_of_a_user_who_is_not_staff_sees_the_validation_state_without_the_validator(
    client: Client,
) -> None:
    version = import_catalogue().catalogue_version
    requirement = Requirement.objects.get(catalogue_version=version, key="example:art1")
    make_validation_decision(requirement, Verdict.ACCEPTED, make_validator(), note="Checked.")
    provision = NationalProvision.objects.get(key="xx:art2:none-found")
    make_validation_decision(provision, Verdict.ACCEPTED, make_validator())
    publish_all(version)
    publish_all(NationalLayerVersion.objects.get(catalogue_version=version))

    status, body = get(
        client, f"{EXAMPLE}/validation", bearer_of(Scope.CATALOGUE_READ, is_staff=False)
    )

    assert status == 200
    accepted = next(record for record in body["records"] if record["key"] == "example:art1")
    assert (accepted["state"], accepted["note"]) == ("accepted", "Checked.")
    [layer] = body["national_layers"]
    records = [*body["records"], *layer["records"]]
    assert {record["validator"] for record in records} == {None}
    assert "@" not in str(body)


# No route signs off a record


def api_operations() -> set[tuple[str, str]]:
    """Every (method, path) the API serves, read from its OpenAPI schema."""
    schema = api.get_openapi_schema(path_prefix="/api/v1")
    return {
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        for method in operations
    }


def test_no_route_lets_a_token_change_a_validation_state() -> None:
    changing = {(method, path) for method, path in api_operations() if method != "GET"}

    # A route added here must touch no validation decision. The second starts an evaluation, which
    # reads the catalogue and writes only its own run.
    assert changing == {
        ("POST", BUNDLES),
        ("POST", "/api/v1/evaluation/gold-sets/{public_id}/runs"),
    }


@pytest.mark.django_db
def test_uploading_a_bundle_adds_no_validation_decision(client: Client) -> None:
    status, _ = upload(client, pack(MINIMAL), bearer_of(Scope.CATALOGUE_WRITE))

    assert status == 201
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_validation_lists_records_in_the_order_the_pages_read_them(client: Client) -> None:
    import_catalogue()

    _, body = get(client, f"{EXAMPLE}/validation", bearer_of(Scope.CATALOGUE_READ))

    assert [record["key"] for record in body["records"]] == [
        "example:art1",
        "example:art1:ev-001",
        "example:art2",
    ]
