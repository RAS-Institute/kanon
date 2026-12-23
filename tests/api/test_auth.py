"""Bearer-token authentication, scopes, the error shape and the staff-only documentation."""

import re

import pytest
from django.http import Http404, HttpRequest
from django.test import Client
from ninja.testing import TestClient

from kanon.accounts import services
from kanon.accounts.models import ApiToken
from kanon.accounts.permissions import Role, Scope
from kanon.api.auth import require_scope
from kanon.api.router import build_api
from tests.factories import make_api_token, make_member, make_organisation, make_user

WHOAMI = "/api/v1/whoami"


def bearer(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


def scoped_test_client() -> TestClient:
    """An API built like the real one, with a route that needs a scope: `/catalogue/<number>`
    answers with the number, or 404 for zero."""
    api = build_api("test-api")

    @api.get("/catalogue/{number}")
    def catalogue(request: HttpRequest, number: int) -> dict[str, int]:
        require_scope(request, Scope.CATALOGUE_WRITE)
        if number == 0:
            raise Http404
        return {"number": number}

    return TestClient(api)


@pytest.mark.django_db
def test_whoami_returns_the_user_organisation_and_scopes(client: Client) -> None:
    organisation = make_organisation("Bound organisation")
    user = make_member(organisation, Role.REVIEWER, email="api.user@example.org")
    issued = make_api_token(user, [Scope.REPORTS_READ, Scope.CATALOGUE_READ], organisation)

    response = client.get(WHOAMI, headers=bearer(issued.plaintext))

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "api.user@example.org"
    assert body["user"]["public_id"] == str(user.public_id)
    assert body["organisation"]["public_id"] == str(organisation.public_id)
    assert body["scopes"] == ["catalogue:read", "reports:read"]


@pytest.mark.django_db
def test_whoami_of_an_unbound_token_has_no_organisation(client: Client) -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    response = client.get(WHOAMI, headers=bearer(issued.plaintext))

    assert response.json()["organisation"] is None


@pytest.mark.django_db
def test_using_a_token_records_when_it_was_last_used(client: Client) -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    client.get(WHOAMI, headers=bearer(issued.plaintext))

    assert ApiToken.objects.get(pk=issued.token.pk).last_used_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "headers",
    [{}, bearer("kanon_not-a-real-token"), {"Authorization": "Basic abc"}],
    ids=["no header", "unknown token", "other scheme"],
)
def test_a_request_without_a_valid_token_gets_401(client: Client, headers: dict[str, str]) -> None:
    response = client.get(WHOAMI, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.django_db
def test_a_revoked_token_gets_401(client: Client) -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    services.revoke_token(user, issued.token)

    response = client.get(WHOAMI, headers=bearer(issued.plaintext))

    assert response.status_code == 401
    assert set(response.json()["error"]) == {"code", "message"}


@pytest.mark.django_db
def test_a_token_of_an_inactive_user_gets_401(client: Client) -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    user.is_active = False
    user.save(update_fields=["is_active"])

    assert client.get(WHOAMI, headers=bearer(issued.plaintext)).status_code == 401


@pytest.mark.django_db
def test_a_token_bound_to_an_organisation_its_user_left_gets_401(client: Client) -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    issued = make_api_token(user, [Scope.REPORTS_READ], organisation)
    organisation.memberships.filter(user=user).delete()

    assert client.get(WHOAMI, headers=bearer(issued.plaintext)).status_code == 401


@pytest.mark.django_db
def test_a_catalogue_write_token_of_a_user_who_lost_staff_status_gets_401(client: Client) -> None:
    user = make_user(is_staff=True)
    issued = make_api_token(user, [Scope.CATALOGUE_WRITE])
    user.is_staff = False
    user.save(update_fields=["is_staff"])

    assert client.get(WHOAMI, headers=bearer(issued.plaintext)).status_code == 401


@pytest.mark.django_db
def test_an_evaluation_token_whose_organisation_stopped_being_evaluation_gets_401(
    client: Client,
) -> None:
    organisation = make_organisation(is_evaluation=True)
    issued = make_api_token(
        make_member(organisation, Role.VIEWER), [Scope.EVALUATION_RUN], organisation
    )
    organisation.is_evaluation = False
    organisation.save(update_fields=["is_evaluation"])

    assert client.get(WHOAMI, headers=bearer(issued.plaintext)).status_code == 401


@pytest.mark.django_db
def test_a_token_without_the_scope_gets_403() -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    response = scoped_test_client().get("/catalogue/1", headers=bearer(issued.plaintext))

    assert response.status_code == 403
    assert response.json() == {
        "error": {
            "code": "scope_required",
            "message": "This token lacks the scope catalogue:write.",
        }
    }


@pytest.mark.django_db
def test_a_token_with_the_scope_is_let_through() -> None:
    issued = make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_WRITE])

    response = scoped_test_client().get("/catalogue/1", headers=bearer(issued.plaintext))

    assert (response.status_code, response.json()) == (200, {"number": 1})


@pytest.mark.django_db
def test_not_found_and_invalid_requests_answer_in_the_error_shape() -> None:
    client = scoped_test_client()
    headers = bearer(make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_WRITE]).plaintext)

    missing = client.get("/catalogue/0", headers=headers)
    invalid = client.get("/catalogue/many", headers=headers)

    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
    assert (invalid.status_code, invalid.json()["error"]["code"]) == (422, "invalid_request")
    assert "number" in invalid.json()["error"]["message"]


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/v1/docs", "/api/v1/openapi.json"])
def test_api_documentation_is_for_staff_only(client: Client, path: str) -> None:
    assert client.get(path).status_code == 302
    client.force_login(make_user())
    assert client.get(path).status_code == 302

    client.force_login(make_user(is_staff=True))
    assert client.get(path).status_code == 200


@pytest.mark.django_db
def test_api_documentation_loads_nothing_from_another_host(client: Client) -> None:
    client.force_login(make_user(is_staff=True))

    page = client.get("/api/v1/docs").content.decode()

    sources = re.findall(r'(?:src|href)="([^"]+)"', page)
    assert sources
    assert all(source.startswith("/") for source in sources)
