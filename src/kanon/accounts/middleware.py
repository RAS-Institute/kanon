"""Resolves the current organisation of each request from the session."""

from collections.abc import Callable

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from kanon.accounts.models import Membership, User
from kanon.accounts.selectors import membership_in

SESSION_KEY = "kanon_organisation_id"


class CurrentOrganisationMiddleware:
    """Sets `request.membership` to the user's membership of the organisation chosen in the
    session, or None. Views read it through `current_membership`, so the membership, role
    included, is fetched once per request.

    Membership is checked on every request, not only when the organisation is chosen, so a
    member removed from an organisation loses access at their next request. A session naming an
    organisation the user does not belong to is cleared rather than trusted.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        # HttpRequest declares no such attribute; current_membership() reads it back typed.
        membership = self._resolve(request)
        request.membership = membership  # type: ignore[attr-defined]  # see line above
        return self.get_response(request)

    @staticmethod
    def _resolve(request: HttpRequest) -> Membership | None:
        organisation_id = request.session.get(SESSION_KEY)
        user = request.user
        if organisation_id is None or not isinstance(user, User):
            return None
        membership = membership_in(user, organisation_id)
        if membership is None:
            del request.session[SESSION_KEY]
        return membership


def current_user(request: HttpRequest) -> User:
    """The logged-in user. For views behind a login check; refuses an anonymous request."""
    user = request.user
    if not isinstance(user, User):
        raise PermissionDenied
    return user


def current_membership(request: HttpRequest) -> Membership | None:
    """The membership `CurrentOrganisationMiddleware` resolved for this request, or None."""
    membership = getattr(request, "membership", None)
    return membership if isinstance(membership, Membership) else None
