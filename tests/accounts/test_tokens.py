"""API tokens: issued once, stored hashed, bound only to the user's own organisations."""

import hashlib

import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse

from kanon.accounts import services, tokens
from kanon.accounts.errors import (
    NoScopeError,
    NotMemberError,
    NotTokenOwnerError,
    ScopeNotHeldError,
)
from kanon.accounts.models import ApiToken, User
from kanon.accounts.permissions import Role, Scope
from tests.factories import (
    make_api_token,
    make_member,
    make_membership,
    make_organisation,
    make_user,
)

TOKENS = reverse("accounts:tokens")


def database_dump() -> str:
    """Every column of every row of the tables a token could be written to, as text."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT row_to_json(t)::text FROM accounts_apitoken t "
            "UNION ALL SELECT row_to_json(e)::text FROM audit_auditevent e"
        )
        return "\n".join(row[0] for row in cursor.fetchall())


@pytest.mark.django_db
def test_the_plaintext_token_is_not_in_the_database() -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    assert issued.plaintext.startswith(tokens.PLAINTEXT_PREFIX)
    assert issued.plaintext not in database_dump()
    stored = ApiToken.objects.get(pk=issued.token.pk)
    assert stored.token_hash == hashlib.sha256(issued.plaintext.encode()).hexdigest()


@pytest.mark.django_db
def test_a_token_carries_at_least_one_scope() -> None:
    with pytest.raises(NoScopeError):
        tokens.create_token(make_user(), name="Empty", scopes=[], organisation=None)

    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_a_token_cannot_be_bound_to_an_organisation_the_user_is_not_a_member_of() -> None:
    with pytest.raises(NotMemberError):
        make_api_token(make_user(), [Scope.REPORTS_READ], make_organisation())

    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_a_deactivated_member_cannot_bind_a_token_to_the_organisation() -> None:
    organisation = make_organisation()
    viewer = make_member(organisation, Role.VIEWER)
    User.objects.filter(pk=viewer.pk).update(is_active=False)
    viewer.refresh_from_db()

    with pytest.raises(NotMemberError):
        make_api_token(viewer, [Scope.REPORTS_READ], organisation)

    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_only_the_tokens_user_can_revoke_it() -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])

    with pytest.raises(NotTokenOwnerError):
        services.revoke_token(make_user(), issued.token)

    assert ApiToken.objects.get(pk=issued.token.pk).revoked_at is None


@pytest.mark.django_db
def test_the_token_page_shows_a_new_token_once(client: Client) -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    client.force_login(user)

    response = client.post(
        reverse("accounts:create-token"),
        {"name": "CLI", "scopes": ["catalogue:read"], "organisation": str(organisation.public_id)},
    )

    token = ApiToken.objects.get(user=user)
    assert response.status_code == 201
    assert "no-store" in response["Cache-Control"]
    plaintext = response.context["issued_token"]
    assert plaintext in response.content.decode()
    assert hashlib.sha256(plaintext.encode()).hexdigest() == token.token_hash
    assert (token.organisation, token.scopes) == (organisation, ["catalogue:read"])
    assert plaintext not in client.get(TOKENS).content.decode()


@pytest.mark.django_db
def test_the_token_form_refuses_another_organisation(client: Client) -> None:
    user = make_member(make_organisation(), Role.OWNER)
    client.force_login(user)

    response = client.post(
        reverse("accounts:create-token"),
        {
            "name": "CLI",
            "scopes": ["reports:read"],
            "organisation": str(make_organisation().public_id),
        },
    )

    assert response.status_code == 302
    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_the_token_page_lists_only_the_users_own_tokens(client: Client) -> None:
    user, other = make_user(), make_user()
    tokens.create_token(user, name="My token", scopes=[Scope.CATALOGUE_READ], organisation=None)
    tokens.create_token(other, name="Their token", scopes=[Scope.CATALOGUE_READ], organisation=None)
    client.force_login(user)

    page = client.get(TOKENS).content.decode()

    assert "My token" in page
    assert "Their token" not in page


@pytest.mark.django_db
def test_a_user_revokes_their_token_through_the_page(client: Client) -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    client.force_login(user)

    response = client.post(reverse("accounts:revoke-token", args=[issued.token.public_id]))

    assert response.status_code == 302
    assert ApiToken.objects.get(pk=issued.token.pk).revoked_at is not None


@pytest.mark.django_db
def test_revoking_another_users_token_is_404(client: Client) -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])
    client.force_login(make_user())

    response = client.post(reverse("accounts:revoke-token", args=[issued.token.public_id]))

    assert response.status_code == 404
    assert ApiToken.objects.get(pk=issued.token.pk).revoked_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("scopes", [[], ["admin:everything"]], ids=["none", "unknown"])
def test_the_database_refuses_a_token_without_a_known_scope(scopes: list[str]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        ApiToken.objects.create(user=make_user(), name="Raw", token_hash="0" * 64, scopes=scopes)


@pytest.mark.django_db
def test_a_user_who_is_not_staff_cannot_obtain_catalogue_write() -> None:
    viewer = make_member(make_organisation(), Role.VIEWER)

    with pytest.raises(ScopeNotHeldError) as refusal:
        tokens.create_token(viewer, name="Push", scopes=[Scope.CATALOGUE_WRITE], organisation=None)

    assert refusal.value.scopes == [Scope.CATALOGUE_WRITE]
    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_staff_obtain_catalogue_write() -> None:
    issued = make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_WRITE])

    assert issued.token.scopes == ["catalogue:write"]


@pytest.mark.django_db
def test_evaluation_run_is_refused_on_a_token_bound_to_an_ordinary_organisation() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    with pytest.raises(ScopeNotHeldError):
        make_api_token(owner, [Scope.EVALUATION_RUN], organisation)

    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_evaluation_run_is_refused_to_a_member_on_an_unbound_token() -> None:
    owner = make_member(make_organisation(is_evaluation=True), Role.OWNER)

    with pytest.raises(ScopeNotHeldError):
        make_api_token(owner, [Scope.EVALUATION_RUN])

    assert not ApiToken.objects.exists()


@pytest.mark.django_db
def test_a_member_of_an_evaluation_organisation_obtains_evaluation_run_bound_to_it() -> None:
    organisation = make_organisation(is_evaluation=True)
    viewer = make_member(organisation, Role.VIEWER)

    issued = make_api_token(viewer, [Scope.EVALUATION_RUN], organisation)

    assert issued.token.scopes == ["evaluation:run"]


@pytest.mark.django_db
def test_staff_obtain_evaluation_run_without_an_organisation() -> None:
    issued = make_api_token(make_user(is_staff=True), [Scope.EVALUATION_RUN])

    assert issued.token.scopes == ["evaluation:run"]


@pytest.mark.django_db
def test_reports_read_needs_a_token_bound_to_an_organisation() -> None:
    staff = make_user(is_staff=True)
    make_membership(staff, make_organisation(), Role.OWNER)

    with pytest.raises(ScopeNotHeldError):
        make_api_token(staff, [Scope.REPORTS_READ])

    assert not ApiToken.objects.exists()


def offered_scopes(client: Client) -> set[str]:
    return {
        value for value, _label in client.get(TOKENS).context["token_form"]["scopes"].field.choices
    }


@pytest.mark.django_db
def test_the_token_form_offers_a_member_the_scopes_a_member_may_hold(client: Client) -> None:
    client.force_login(make_member(make_organisation(), Role.OWNER))

    assert offered_scopes(client) == {"catalogue:read", "reports:read"}


@pytest.mark.django_db
def test_the_token_form_offers_a_user_without_organisation_only_catalogue_read(
    client: Client,
) -> None:
    client.force_login(make_user())

    assert offered_scopes(client) == {"catalogue:read"}


@pytest.mark.django_db
def test_the_token_form_offers_staff_the_catalogue_and_evaluation_scopes(client: Client) -> None:
    client.force_login(make_user(is_staff=True))

    assert offered_scopes(client) == {"catalogue:read", "catalogue:write", "evaluation:run"}


@pytest.mark.django_db
def test_the_token_form_offers_evaluation_run_to_a_member_of_an_evaluation_organisation(
    client: Client,
) -> None:
    client.force_login(make_member(make_organisation(is_evaluation=True), Role.VIEWER))

    assert "evaluation:run" in offered_scopes(client)


@pytest.mark.django_db
def test_the_token_form_refuses_a_scope_it_does_not_offer(client: Client) -> None:
    client.force_login(make_member(make_organisation(), Role.OWNER))

    response = client.post(
        reverse("accounts:create-token"), {"name": "CLI", "scopes": ["catalogue:write"]}
    )

    assert response.status_code == 302
    assert not ApiToken.objects.exists()
