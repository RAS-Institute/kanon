"""What ends an API token besides its holder: deactivating the
user, an administrator resetting their password and removing the membership, each for good; and
a superuser, in the admin."""

from collections.abc import Callable
from functools import partial

import pytest
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from kanon.accounts import services, tokens
from kanon.accounts.errors import NotMemberError, PasswordChangedError, SuperuserRequiredError
from kanon.accounts.models import ApiToken, Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.concurrency import run_held_up
from tests.factories import (
    make_api_token,
    make_member,
    make_membership,
    make_organisation,
    make_superuser,
    make_user,
)

TOKEN_ADMIN = "/admin/accounts/apitoken/"  # noqa: S105 -- a path, not a secret
NEW_PASSWORD = "a new battery staple horse"  # noqa: S105 -- test data, not a secret


def revocations() -> list[tuple[User | None, str, object, Organisation | None]]:
    """Every revocation recorded: who did it, of which token, why, in which organisation."""
    events = AuditEvent.objects.filter(action=actions.API_TOKEN_REVOKED).order_by("pk")
    return [
        (event.actor, event.target_id, event.data["reason"], event.organisation) for event in events
    ]


@pytest.mark.django_db
def test_deactivating_a_user_revokes_all_their_tokens_for_good() -> None:
    root, organisation = make_superuser(), make_organisation()
    user = make_member(organisation, Role.VIEWER)
    unbound = make_api_token(user, [Scope.CATALOGUE_READ])
    bound = make_api_token(user, [Scope.REPORTS_READ], organisation)

    services.set_user_flags(root, user, services.UserFlags(is_active=False))
    assert tokens.authenticate(unbound.plaintext) is None
    services.set_user_flags(root, user, services.UserFlags(is_active=True))

    assert tokens.authenticate(unbound.plaintext) is None
    assert tokens.authenticate(bound.plaintext) is None
    assert revocations() == [
        (root, str(unbound.token.pk), "user_deactivated", None),
        (root, str(bound.token.pk), "user_deactivated", organisation),
    ]


@pytest.mark.django_db
def test_changing_a_flag_other_than_active_revokes_no_token() -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])

    services.set_user_flags(make_superuser(), user, services.UserFlags(is_validator=True))

    assert tokens.authenticate(issued.plaintext) is not None


@pytest.mark.django_db
@pytest.mark.parametrize("password", [NEW_PASSWORD, None], ids=["new", "disabled"])
def test_an_administrators_password_reset_revokes_all_the_users_tokens(
    password: str | None,
) -> None:
    root, organisation = make_superuser(), make_organisation()
    user = make_member(organisation, Role.VIEWER)
    unbound = make_api_token(user, [Scope.CATALOGUE_READ])
    bound = make_api_token(user, [Scope.REPORTS_READ], organisation)

    services.set_user_password(root, user, password)

    assert tokens.authenticate(unbound.plaintext) is None
    assert tokens.authenticate(bound.plaintext) is None
    assert revocations() == [
        (root, str(unbound.token.pk), "password_reset", None),
        (root, str(bound.token.pk), "password_reset", organisation),
    ]


@pytest.mark.django_db
def test_removing_a_membership_revokes_that_organisations_tokens_for_good() -> None:
    organisation, other = make_organisation(), make_organisation()
    owner = make_member(organisation, Role.OWNER)
    user = make_member(organisation, Role.VIEWER)
    make_membership(user, other, Role.VIEWER)
    removed = make_api_token(user, [Scope.REPORTS_READ], organisation)
    elsewhere = make_api_token(user, [Scope.REPORTS_READ], other)
    unbound = make_api_token(user, [Scope.CATALOGUE_READ])
    colleague = make_api_token(owner, [Scope.REPORTS_READ], organisation)

    services.remove_member(owner, organisation.memberships.get(user=user))
    assert tokens.authenticate(removed.plaintext) is None
    services.add_member(owner, organisation, email=user.email, role=Role.VIEWER)

    assert tokens.authenticate(removed.plaintext) is None
    for kept in (elsewhere, unbound, colleague):
        assert tokens.authenticate(kept.plaintext) is not None
    assert revocations() == [(owner, str(removed.token.pk), "membership_removed", organisation)]


@pytest.mark.django_db
def test_a_token_revoked_before_keeps_its_first_revocation() -> None:
    root, user = make_superuser(), make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    services.revoke_token(user, issued.token)
    first = ApiToken.objects.get(pk=issued.token.pk).revoked_at

    services.set_user_flags(root, user, services.UserFlags(is_active=False))

    assert ApiToken.objects.get(pk=issued.token.pk).revoked_at == first
    assert revocations() == [(user, str(issued.token.pk), "by_holder", None)]


def deactivate(root: User, user: User) -> None:
    services.set_user_flags(root, user, services.UserFlags(is_active=False))


def remove(root: User, user: User) -> None:
    services.remove_member(root, user.memberships.get())


def reset(root: User, user: User) -> None:
    services.set_user_password(root, user, NEW_PASSWORD)


def member_and_superuser() -> tuple[Organisation, User, User]:
    """An organisation, a member of it, and a superuser who may end the member's access."""
    organisation, root = make_organisation(), make_superuser()
    make_membership(root, organisation, Role.OWNER)
    return organisation, make_member(organisation, Role.VIEWER), root


def as_authenticated(user: User) -> User:
    """The user as another request read them, which no change made to `user` here reaches."""
    return User.objects.get(pk=user.pk)


@pytest.mark.usefixtures("committed_db")
@pytest.mark.parametrize(
    ("end_access", "refusal"),
    [(deactivate, NotMemberError), (remove, NotMemberError), (reset, PasswordChangedError)],
)
def test_a_token_asked_for_while_access_ends_is_refused(
    end_access: Callable[[User, User], None], refusal: type[Exception]
) -> None:
    organisation, user, root = member_and_superuser()
    issue = partial(make_api_token, as_authenticated(user), [Scope.REPORTS_READ], organisation)

    with pytest.raises(refusal):
        run_held_up(partial(end_access, root, user), issue)

    assert not user.api_tokens.exists()


@pytest.mark.usefixtures("committed_db")
@pytest.mark.parametrize("end_access", [deactivate, remove, reset])
def test_access_that_ends_while_a_token_is_issued_revokes_it(
    end_access: Callable[[User, User], None],
) -> None:
    organisation, user, root = member_and_superuser()
    issue = partial(make_api_token, as_authenticated(user), [Scope.REPORTS_READ], organisation)

    run_held_up(issue, partial(end_access, root, user))

    assert user.api_tokens.get().revoked_at is not None


@pytest.mark.usefixtures("committed_db")
def test_a_session_that_a_password_reset_ends_creates_no_token(client: Client) -> None:
    """The request passes its session check before the reset commits, and issues after it."""
    user, root = make_user(), make_superuser()
    client.force_login(user)
    form = {"name": "Kept for later", "scopes": [Scope.CATALOGUE_READ.value]}

    response = run_held_up(
        partial(reset, root, user), partial(client.post, reverse("accounts:create-token"), form)
    )

    assert not user.api_tokens.exists()
    (message,) = get_messages(response.wsgi_request)
    assert "Your password was changed" in str(message)


@pytest.mark.django_db
def test_a_superuser_lists_every_token_in_the_admin_without_its_hash(client: Client) -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    issued = make_api_token(user, [Scope.REPORTS_READ], organisation)
    client.force_login(make_superuser())

    for path in (TOKEN_ADMIN, f"{TOKEN_ADMIN}{issued.token.pk}/change/"):
        page = client.get(path).content.decode()
        assert issued.token.name in page
        assert user.email in page
        assert issued.plaintext not in page
        assert issued.token.token_hash not in page


@pytest.mark.django_db
def test_the_token_admin_refuses_a_filter_on_the_hash(client: Client) -> None:
    issued = make_api_token(make_user(), [Scope.CATALOGUE_READ])
    client.force_login(make_superuser())

    guess = {"token_hash__startswith": issued.token.token_hash[0]}

    assert client.get(TOKEN_ADMIN, guess).status_code == 400


@pytest.mark.django_db
def test_a_superuser_revokes_another_users_token_in_the_admin(client: Client) -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    revoked = make_api_token(user, [Scope.REPORTS_READ], organisation)
    kept = make_api_token(user, [Scope.REPORTS_READ], organisation)
    root = make_superuser()
    client.force_login(root)

    response = client.post(
        TOKEN_ADMIN, {"action": "revoke_selected", "_selected_action": [revoked.token.pk]}
    )

    assert response.status_code == 302
    assert tokens.authenticate(revoked.plaintext) is None
    assert tokens.authenticate(kept.plaintext) is not None
    assert revocations() == [(root, str(revoked.token.pk), "by_superuser", organisation)]


@pytest.mark.django_db
def test_the_token_admin_adds_changes_and_deletes_nothing(client: Client) -> None:
    token = make_api_token(make_user(), [Scope.CATALOGUE_READ]).token
    client.force_login(make_superuser())
    change = f"{TOKEN_ADMIN}{token.pk}/change/"

    assert client.get(f"{TOKEN_ADMIN}add/").status_code == 403
    assert client.post(change, {"name": "Renamed"}).status_code == 403
    assert client.post(f"{TOKEN_ADMIN}{token.pk}/delete/", {"post": "yes"}).status_code == 403


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_reach_other_users_tokens(client: Client) -> None:
    token = make_api_token(make_user(), [Scope.CATALOGUE_READ]).token
    staff = make_user(is_staff=True)
    client.force_login(staff)
    revoke = {"action": "revoke_selected", "_selected_action": [token.pk]}

    assert client.get(TOKEN_ADMIN).status_code == 403
    assert client.get(f"{TOKEN_ADMIN}{token.pk}/change/").status_code == 403
    assert client.post(TOKEN_ADMIN, revoke).status_code == 403
    with pytest.raises(SuperuserRequiredError):
        services.revoke_any_tokens(staff, ApiToken.objects.all())
    assert ApiToken.objects.get(pk=token.pk).revoked_at is None
