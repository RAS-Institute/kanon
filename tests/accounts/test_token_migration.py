"""Migration 0004: tokens of people who had lost access before it are revoked."""

import pytest

from kanon.accounts import tokens
from kanon.accounts.models import ApiToken, Membership, Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.accounts.tokens import IssuedToken
from tests.factories import make_api_token, make_member, make_membership, make_organisation
from tests.migrations import migrate

BEFORE = ("accounts", "0003_user_email_unique_ignoring_case")
AFTER = ("accounts", "0004_revoke_tokens_of_lost_access")


def bound_token(user: User, organisation: Organisation) -> IssuedToken:
    return make_api_token(user, [Scope.REPORTS_READ], organisation)


def unbound_token(user: User) -> IssuedToken:
    return make_api_token(user, [Scope.CATALOGUE_READ])


def is_revoked(issued: IssuedToken) -> bool:
    return ApiToken.objects.get(pk=issued.token.pk).revoked_at is not None


@pytest.fixture(autouse=True)
def _before_the_migration(latest_migrations_after: None) -> None:  # noqa: ARG001 -- requested for its setup
    migrate(BEFORE)


def test_tokens_of_a_user_who_was_deactivated_are_revoked_for_good() -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    issued = [unbound_token(user), bound_token(user, organisation)]
    # Written past the service, which revokes them now and did not before.
    User.objects.filter(pk=user.pk).update(is_active=False)

    migrate(AFTER)
    User.objects.filter(pk=user.pk).update(is_active=True)

    assert [tokens.authenticate(token.plaintext) for token in issued] == [None, None]


def test_only_tokens_of_the_organisation_a_user_left_are_revoked() -> None:
    left, kept = make_organisation(), make_organisation()
    user = make_member(left, Role.VIEWER)
    make_membership(user, kept, Role.VIEWER)
    of_left, of_kept, unbound = (
        bound_token(user, left),
        bound_token(user, kept),
        unbound_token(user),
    )
    colleague = bound_token(make_member(left, Role.VIEWER), left)
    Membership.objects.filter(user=user, organisation=left).delete()

    migrate(AFTER)

    assert is_revoked(of_left)
    assert [is_revoked(token) for token in (of_kept, unbound, colleague)] == [False] * 3


def test_a_token_revoked_earlier_keeps_its_date_and_reversing_restores_none() -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.VIEWER)
    earlier, lapsed = unbound_token(user), bound_token(user, organisation)
    revoked_at = lapsed.token.created_at
    ApiToken.objects.filter(pk=earlier.token.pk).update(revoked_at=revoked_at)
    User.objects.filter(pk=user.pk).update(is_active=False)

    migrate(AFTER)
    migrate(BEFORE)
    reversed_state = is_revoked(lapsed)
    migrate(AFTER)

    assert ApiToken.objects.get(pk=earlier.token.pk).revoked_at == revoked_at
    assert reversed_state
