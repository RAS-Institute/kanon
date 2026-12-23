"""API tokens: issue one, and resolve a presented token to who it acts for. They are revoked in
`kanon.accounts.services`, with the changes that end a user's access.

A token is `kanon_` followed by 256 random bits in URL-safe base64. The prefix lets a secret
scanner recognise a leaked token; the database keeps only the SHA-256 of the whole string.
"""

import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from django.db import transaction
from django.utils import timezone

from kanon.accounts.errors import (
    NoScopeError,
    PasswordChangedError,
    ScopeNotHeldError,
)
from kanon.accounts.models import ApiToken, Organisation, User
from kanon.accounts.permissions import Scope, TokenHolder, is_active_staff, scopes_held_by
from kanon.accounts.selectors import membership_in, organisations_of_user
from kanon.accounts.services import require_membership
from kanon.audit import actions
from kanon.audit import services as audit

PLAINTEXT_PREFIX: Final = "kanon_"
_TOKEN_BYTES: Final = 32


@dataclass(frozen=True)
class IssuedToken:
    """A new token and its plaintext, which exists only here and is shown to the user once."""

    token: ApiToken
    plaintext: str


@dataclass(frozen=True)
class TokenIdentity:
    """Who a presented token acts for: its user, its organisation (None when the token is not
    bound to one) and its scopes."""

    user: User
    organisation: Organisation | None
    scopes: frozenset[Scope]


def hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


def create_token(
    actor: User, *, name: str, scopes: Iterable[Scope], organisation: Organisation | None
) -> IssuedToken:
    """Issue a token for the acting user. A token bound to an organisation needs the user to
    be an active member of it, in any role, and the user must be allowed to hold every scope on
    a token bound so (`SCOPE_HOLDERS`). Each API route then checks that the token carries the
    scope it needs.

    No token outlives the end of its user's access. Deactivating the user, resetting their
    password and removing a membership take the row lock taken here, so each either finds the
    token and revokes it, or has committed before the checks, which then refuse the token:
    `scopes_held_by` is not asked for a user who is no longer active, `require_membership`
    finds a removed membership, and the comparison of the stored password with the one `actor`
    was authenticated with finds a reset, which leaves the user active and a member."""
    scope_values = sorted(set(scopes))
    if not scope_values:
        raise NoScopeError
    plaintext = PLAINTEXT_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=actor.pk)
        if user.password != actor.password:
            raise PasswordChangedError
        if organisation is not None:
            require_membership(user, organisation)
        held = scopes_held_by(_holder(user, organisation)) if user.is_active else frozenset()
        refused = sorted(set(scope_values) - held)
        if refused:
            raise ScopeNotHeldError(refused)
        token = ApiToken.objects.create(
            user=actor,
            organisation=organisation,
            name=name,
            token_hash=hash_token(plaintext),
            scopes=scope_values,
        )
        audit.record(
            actor, actions.API_TOKEN_CREATED, token, {"scopes": scope_values}, organisation
        )
    return IssuedToken(token=token, plaintext=plaintext)


def scopes_user_may_hold(user: User) -> list[Scope]:
    """The scopes the user may hold on some token, unbound or bound to one of the user's
    organisations, in `Scope` order. The token form offers these; `create_token` checks the
    binding actually chosen."""
    held = frozenset[Scope]().union(
        *(
            scopes_held_by(_holder(user, organisation))
            for organisation in [None, *organisations_of_user(user)]
        )
    )
    return [scope for scope in Scope if scope in held]


def authenticate(plaintext: str) -> TokenIdentity | None:
    """The identity a presented token acts for, or None when it must be refused.

    Refused: an unknown or revoked token, and a token its user may no longer use (see
    `_may_still_use`), which is checked at every use, as the session's membership is in
    `CurrentOrganisationMiddleware`.

    The token is found by the SHA-256 of what was presented, with no constant-time compare
    after it. None is needed: the token is 256 random bits, so what an attacker could learn from
    the timing of the index lookup is how many leading characters of a hash they chose match a
    stored hash, and a matching hash prefix tells them nothing about any token's plaintext.
    """
    token = (
        ApiToken.objects.filter(token_hash=hash_token(plaintext), revoked_at__isnull=True)
        .select_related("user", "organisation")
        .first()
    )
    if token is None or not _may_still_use(token):
        return None
    ApiToken.objects.filter(pk=token.pk).update(last_used_at=timezone.now())
    return TokenIdentity(
        user=token.user,
        organisation=token.organisation,
        scopes=frozenset(Scope(scope) for scope in token.scopes),
    )


def _may_still_use(token: ApiToken) -> bool:
    """Its user is active, is still a member of the organisation the token is bound to, and may
    still hold every scope the token carries (a user who lost staff status loses
    `catalogue:write`)."""
    if not token.user.is_active or not _still_member(token):
        return False
    return set(token.scopes) <= scopes_held_by(_holder(token.user, token.organisation))


def _still_member(token: ApiToken) -> bool:
    return token.organisation_id is None or (
        membership_in(token.user, token.organisation_id) is not None
    )


def _holder(user: User, organisation: Organisation | None) -> TokenHolder:
    """The facts `SCOPE_HOLDERS` reads. Call it only for an organisation the user is a member
    of, once that membership has been checked."""
    return TokenHolder(
        is_active_staff=is_active_staff(user),
        bound_to_organisation=organisation is not None,
        bound_to_evaluation_organisation=organisation is not None and organisation.is_evaluation,
    )
