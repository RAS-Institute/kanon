"""Bearer-token authentication and the scope check every route that needs a scope makes."""

from typing import override

from django.http import HttpRequest
from ninja.errors import AuthenticationError
from ninja.security import HttpBearer

from kanon.accounts import tokens
from kanon.accounts.permissions import Scope
from kanon.accounts.tokens import TokenIdentity
from kanon.api.errors import ScopeRequiredError


class BearerTokenAuth(HttpBearer):
    """Resolves `Authorization: Bearer <token>` to the token's user, organisation and scopes.

    An unknown, revoked or no longer valid token resolves to None, which django-ninja answers
    with 401 before the route runs.
    """

    @override
    def authenticate(self, request: HttpRequest, token: str) -> TokenIdentity | None:
        return tokens.authenticate(token)


def identity(request: HttpRequest) -> TokenIdentity:
    """The identity `BearerTokenAuth` resolved for this request."""
    resolved = getattr(request, "auth", None)
    if not isinstance(resolved, TokenIdentity):
        raise AuthenticationError
    return resolved


def require_scope(request: HttpRequest, scope: Scope) -> TokenIdentity:
    """The request's identity, if its token carries `scope`; 403 otherwise."""
    resolved = identity(request)
    if scope not in resolved.scopes:
        raise ScopeRequiredError(scope)
    return resolved
