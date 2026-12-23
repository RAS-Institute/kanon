"""View mixins shared by every app's pages: organisation pages, and staff pages."""

from typing import Any, ClassVar

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.shortcuts import redirect
from django.utils.translation import gettext as _

from kanon.accounts.middleware import current_membership, current_user
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability, Role, is_active_staff, role_has_capability


class OrganisationRequiredMixin(LoginRequiredMixin):
    """Requires a logged-in user with a current organisation; sends anyone else to choose one.

    Sets `self.user`, `self.organisation` and `self.role` for the view. The organisation comes
    only from the session, checked against the user's memberships by
    `CurrentOrganisationMiddleware`, never from the URL or the request body.
    """

    user: User
    organisation: Organisation
    role: Role

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        membership = current_membership(request)
        if membership is None:
            messages.info(request, _("Choose an organisation first."))
            return redirect("accounts:organisations")
        self.user = current_user(request)
        self.organisation = membership.organisation
        self.role = Role(membership.role)
        self.refuse_unless_permitted()
        return super().dispatch(request, *args, **kwargs)

    def refuse_unless_permitted(self) -> None:
        """Raise `PermissionDenied` when the role resolved above may not see this page. Any
        member may see an organisation page; a subclass narrows that."""


class RoleRequiredMixin(OrganisationRequiredMixin):
    """Also requires the user's role in the current organisation to grant `capability`.

    The role is the one `OrganisationRequiredMixin` resolved for this request. Services check
    the same capability again; this check only keeps a refused page from rendering at all. A
    user without the capability gets 403.
    """

    capability: ClassVar[Capability]

    def refuse_unless_permitted(self) -> None:
        if not role_has_capability(self.role, self.capability):
            raise PermissionDenied


class StaffRequiredMixin(UserPassesTestMixin):
    """Active staff only: anyone else logged in gets 403, and a visitor is sent to log in.

    For pages of what organisations share, which belong to no organisation. Services check the
    same rule again (`kanon.accounts.permissions.is_active_staff`).
    """

    request: HttpRequest

    def test_func(self) -> bool:
        return is_active_staff(self.request.user)
