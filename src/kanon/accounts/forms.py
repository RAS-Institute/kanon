"""Forms for organisations, members and the admin's user pages."""

from typing import Any, override

from django import forms
from django.contrib.auth.forms import AdminUserCreationForm, PasswordChangeForm
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from kanon.accounts.login_throttle import LockoutKind
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.accounts.selectors import organisations_of_user
from kanon.accounts.tokens import scopes_user_may_hold
from kanon.web.django_bases import ModelForm, UserChangeForm


class OrganisationForm(ModelForm[Organisation]):
    class Meta:
        model = Organisation
        fields = ("name", "slug")


class AddMemberForm(forms.Form):
    email = forms.EmailField(label=_("Email address of an existing user"))
    role = forms.TypedChoiceField(label=_("Role"), choices=Role.choices, coerce=Role)


class ChangeRoleForm(forms.Form):
    role = forms.TypedChoiceField(label=_("Role"), choices=Role.choices, coerce=Role)


class LiftLockoutForm(forms.Form):
    kind = forms.TypedChoiceField(choices=LockoutKind.choices, coerce=LockoutKind)
    value = forms.CharField()


class ApiTokenForm(forms.Form):
    """A new API token. The organisations offered are the user's own, and the scopes those the
    user may hold on some token; the service checks both again for the binding chosen."""

    name = forms.CharField(label=_("Name"), max_length=100)

    def __init__(self, user: User, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["scopes"] = forms.TypedMultipleChoiceField(
            label=_("Scopes"),
            choices=[(scope.value, scope.label) for scope in scopes_user_may_hold(user)],
            coerce=Scope,
            widget=forms.CheckboxSelectMultiple,
        )
        self.fields["organisation"] = forms.ModelChoiceField(
            label=_("Organisation"),
            queryset=organisations_of_user(user),
            to_field_name="public_id",
            required=False,
            empty_label=_("None: the token is not bound to an organisation"),
        )


class UserAdminCreationForm(AdminUserCreationForm):
    """The admin's add-user form for a user identified by email rather than a username."""

    class Meta:
        model = User
        fields = ("email", "name")

    def chosen_password(self) -> str | None:
        """The password typed, or None when staff chose that the user cannot log in with one.
        Call it on a valid form."""
        if not self.cleaned_data["set_usable_password"]:
            return None
        return str(self.cleaned_data["password1"])


class UserAdminChangeForm(UserChangeForm[User]):
    class Meta:
        model = User
        fields = "__all__"


class OwnPasswordForm(PasswordChangeForm):
    """Django's password change form, except that it does not check the current password:
    `services.change_own_password` does, through `authenticate()`, so that a wrong one counts
    as a failed login. A form that checked it first would refuse a wrong
    guess without a failed login being recorded."""

    @override
    @sensitive_variables("old_password")
    def clean_old_password(self) -> str:
        old_password: str = self.cleaned_data["old_password"]
        return old_password
