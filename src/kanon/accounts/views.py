"""Organisation picker and switch, the member pages of the current organisation, the user's
own API tokens and the user's own password, and the login lockouts for staff.

Login and logout are Django's own views (see `urls.py`). Every change goes through
`kanon.accounts.services`, which check the acting user's capability again.
"""

from typing import Any, ClassVar, override
from uuid import UUID

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import PasswordChangeView
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.functional import Promise
from django.utils.translation import gettext, gettext_lazy
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from kanon.accounts import login_throttle, services, tokens
from kanon.accounts.errors import AccountsError
from kanon.accounts.forms import (
    AddMemberForm,
    ApiTokenForm,
    ChangeRoleForm,
    LiftLockoutForm,
    OrganisationForm,
    OwnPasswordForm,
)
from kanon.accounts.middleware import SESSION_KEY, current_user
from kanon.accounts.models import Membership
from kanon.accounts.permissions import Capability, Role, is_active_staff, role_has_capability
from kanon.accounts.selectors import (
    members_of_organisation,
    memberships_of_user,
    tokens_of_user,
)
from kanon.web.mixins import RoleRequiredMixin, StaffRequiredMixin
from kanon.web.posted_forms import posted_form_is_valid


class OrganisationPickerView(LoginRequiredMixin, TemplateView):
    template_name = "accounts/organisations.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        user = current_user(self.request)
        context = super().get_context_data(**kwargs)
        context["memberships"] = memberships_of_user(user)
        context["organisation_form"] = OrganisationForm() if is_active_staff(user) else None
        return context


class SwitchOrganisationView(LoginRequiredMixin, View):
    """Makes an organisation the current one; 404 unless the user is a member of it."""

    def post(self, request: HttpRequest, organisation_id: UUID) -> HttpResponseRedirect:
        membership = get_object_or_404(
            memberships_of_user(current_user(request)), organisation__public_id=organisation_id
        )
        request.session[SESSION_KEY] = membership.organisation_id
        return redirect("accounts:members")


class CreateOrganisationView(StaffRequiredMixin, View):
    """Staff create an organisation and become its first owner."""

    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        form = OrganisationForm(request.POST)
        if not posted_form_is_valid(request, form):
            return redirect("accounts:organisations")
        organisation = services.create_organisation(current_user(request), **form.cleaned_data)
        request.session[SESSION_KEY] = organisation.pk
        return redirect("accounts:members")


class MemberListView(RoleRequiredMixin, TemplateView):
    capability = Capability.READ
    template_name = "accounts/members.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["organisation"] = self.organisation
        context["memberships"] = members_of_organisation(self.organisation)
        context["can_manage_members"] = role_has_capability(self.role, Capability.MANAGE_MEMBERS)
        context["add_member_form"] = AddMemberForm()
        context["roles"] = Role.choices
        return context


class MemberChangeView(RoleRequiredMixin, View):
    """A form post that changes the current organisation's members, then returns to the list.

    A refused change (the last owner, an unknown user) is reported as a message on the list.
    """

    capability = Capability.MANAGE_MEMBERS
    success_message: ClassVar[Promise]
    # A change with nothing to fill in posts an empty form, which always validates.
    form_class: ClassVar[type[forms.Form]] = forms.Form

    def post(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        form = self.form_class(request.POST)
        if not posted_form_is_valid(request, form):
            return redirect("accounts:members")
        try:
            self.change(form.cleaned_data, **kwargs)
        except AccountsError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, str(self.success_message))
        return redirect("accounts:members")

    def change(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Make the change, from the form's cleaned data and the URL's arguments."""
        raise NotImplementedError

    def member(self, membership_id: UUID) -> Membership:
        """A member of the current organisation; another organisation's member is a 404."""
        return get_object_or_404(
            members_of_organisation(self.organisation), public_id=membership_id
        )


class AddMemberView(MemberChangeView):
    success_message = gettext_lazy("The member was added.")
    form_class = AddMemberForm

    @override
    def change(self, data: dict[str, Any], **kwargs: Any) -> None:
        services.add_member(self.user, self.organisation, **data)


class ChangeRoleView(MemberChangeView):
    success_message = gettext_lazy("The role was changed.")
    form_class = ChangeRoleForm

    @override
    def change(self, data: dict[str, Any], **kwargs: Any) -> None:
        services.change_role(self.user, self.member(kwargs["membership_id"]), **data)


class RemoveMemberView(MemberChangeView):
    success_message = gettext_lazy("The member was removed.")

    @override
    def change(self, data: dict[str, Any], **kwargs: Any) -> None:
        services.remove_member(self.user, self.member(kwargs["membership_id"]))


class ApiTokenListView(LoginRequiredMixin, TemplateView):
    """The user's own API tokens, and the form that creates one."""

    template_name = "accounts/tokens.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        user = current_user(self.request)
        context = super().get_context_data(**kwargs)
        context["tokens"] = tokens_of_user(user)
        context["token_form"] = ApiTokenForm(user)
        return context


@method_decorator(never_cache, name="dispatch")
class CreateApiTokenView(LoginRequiredMixin, View):
    """Creates a token and shows its plaintext in this one response, which no cache may keep.

    The plaintext is rendered directly rather than carried through a redirect, so it is never
    written to the session or any other store.
    """

    def post(self, request: HttpRequest) -> HttpResponse:
        user = current_user(request)
        form = ApiTokenForm(user, request.POST)
        if not posted_form_is_valid(request, form):
            return redirect("accounts:tokens")
        try:
            issued = tokens.create_token(user, **form.cleaned_data)
        except AccountsError as error:
            messages.error(request, str(error))
            return redirect("accounts:tokens")
        context = {
            "tokens": tokens_of_user(user),
            "token_form": ApiTokenForm(user),
            "issued_token": issued.plaintext,
        }
        return render(request, "accounts/tokens.html", context, status=201)


class RevokeApiTokenView(LoginRequiredMixin, View):
    """Revokes one of the user's own tokens; another user's token is a 404."""

    def post(self, request: HttpRequest, token_id: UUID) -> HttpResponseRedirect:
        user = current_user(request)
        services.revoke_token(user, get_object_or_404(tokens_of_user(user), public_id=token_id))
        messages.success(request, gettext("The token was revoked."))
        return redirect("accounts:tokens")


class ChangeOwnPasswordView(PasswordChangeView):
    """Any logged-in user changes their own password, giving their current one first.

    Django's view brings the login check, CSRF protection and the scrubbing of the posted
    passwords from error reports; the change itself goes through `change_own_password`, which
    checks the current password through `authenticate()` and records the event, instead of the
    form's `save`. The session the change was made from is kept; the user's other sessions end.
    """

    template_name = "accounts/password.html"
    success_url = reverse_lazy("accounts:organisations")
    form_class = OwnPasswordForm

    @override
    def form_valid(self, form: OwnPasswordForm) -> HttpResponse:
        try:
            user = services.change_own_password(
                self.request,
                current_user(self.request),
                form.cleaned_data["old_password"],
                form.cleaned_data["new_password1"],
            )
        except AccountsError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        update_session_auth_hash(self.request, user)
        messages.success(self.request, gettext("Your password was changed."))
        return HttpResponseRedirect(self.get_success_url())


def _cooloff_minutes() -> int:
    return int(settings.AXES_COOLOFF_TIME.total_seconds() // 60)


def locked_out(request: HttpRequest, _response: HttpResponse, _credentials: object) -> HttpResponse:
    """What a locked login gets in place of the page's own answer (`AXES_LOCKOUT_CALLABLE`). It
    repeats nothing that was typed and counts nothing, so it is the same for every name."""
    return render(request, "accounts/locked_out.html", {"minutes": _cooloff_minutes()}, status=429)


@method_decorator(never_cache, name="dispatch")
class LockoutListView(StaffRequiredMixin, TemplateView):
    template_name = "accounts/lockouts.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["lockouts"] = login_throttle.current_lockouts()
        context["limit"] = settings.AXES_FAILURE_LIMIT
        context["minutes"] = _cooloff_minutes()
        return context


class LiftLockoutView(StaffRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        form = LiftLockoutForm(request.POST)
        if posted_form_is_valid(request, form):
            if login_throttle.lift_lockout(current_user(request), **form.cleaned_data):
                messages.success(request, gettext("The lockout was lifted."))
            else:
                messages.info(request, gettext("The lockout had already ended."))
        return redirect("accounts:lockouts")
