"""Django admin: where staff create users (there is no self-service sign-up).

Every change the admin makes to a user goes through `kanon.accounts.services`, with the admin user
as the actor, so each leaves an audit event: creating the user; changing their access flags, groups,
own permissions or email address; setting or disabling their password; and deleting them, which
removes each membership with its own event and is refused while the user is an organisation's last
active owner. Only the name is saved without an event. Only an active superuser may add, change or
delete a user; other staff with the permission to view users see them read-only, and the services
refuse them too. Organisations and memberships are shown but not created or deleted here: those
changes go through the services too, which keep every organisation with at least one owner
(`manage.py addowner` restores one). An organisation's evaluation flag is changed through its
service, with an event; its name and slug are saved without one. Groups, which grant their
permissions to every member, are added, changed and deleted by an active superuser only, through
services that record each change; other staff do not reach the Group admin at all. An active
superuser also lists every user's API tokens and revokes any of them; no page shows a token's hash.
"""

import copy
from functools import partial
from typing import Any, override

from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from kanon.accounts import services
from kanon.accounts.forms import UserAdminChangeForm, UserAdminCreationForm
from kanon.accounts.middleware import current_user
from kanon.accounts.models import ApiToken, Membership, Organisation, User
from kanon.accounts.permissions import is_active_superuser
from kanon.accounts.selectors import organisations_only_owned_by
from kanon.web.django_bases import (
    AdminPasswordChangeForm,
    ModelAdmin,
    ReadOnlyModelAdmin,
)
from kanon.web.django_bases import UserAdmin as DjangoUserAdmin


class UserAdminPasswordForm(AdminPasswordChangeForm[User]):
    """The admin's set-password form, saving through `set_user_password` for `actor`."""

    def __init__(self, actor: User, user: User, *args: Any, **kwargs: Any) -> None:
        super().__init__(user, *args, **kwargs)
        self.actor = actor

    @override
    def save(self, commit: bool = True) -> User:
        """Save through the service whatever `commit` says: Django's view always commits, and
        a password set without its event is what this form exists to prevent."""
        del commit  # deliberately unread, for the reason above
        password = (
            self.cleaned_data["password1"] if self.cleaned_data["set_usable_password"] else None
        )
        return services.set_user_password(self.actor, self.user, password)


def _is_active_superuser(request: HttpRequest) -> bool:
    # Not `current_user`, which refuses an anonymous request: the admin's login page asks too,
    # to list the apps the visitor may see, and was a 403 to everyone it is for.
    return is_active_superuser(request.user)


class SuperuserChangesAdmin[M: Model](ModelAdmin[M]):
    """Adding, changing and deleting, for active superusers only, whatever permissions other
    staff hold: Django's change permission on users would let them set a superuser's password
    or grant themselves every permission, and on groups grant their own group every permission.
    Django's password view asks `has_change_permission` too."""

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return _is_active_superuser(request)

    @override
    def has_change_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return _is_active_superuser(request)

    @override
    def has_delete_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return _is_active_superuser(request)


# The stubs bind UserAdmin to AbstractUser, which has a username; Kanon's User does not. At run
# time UserAdmin works with any user model whose forms and fieldsets are given below.
@admin.register(User)
class UserAdmin(SuperuserChangesAdmin[Any], DjangoUserAdmin[Any]):
    form = UserAdminChangeForm
    add_form = UserAdminCreationForm
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (_("Profile"), {"fields": ("name",)}),
        (
            _("Access"),
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_validator",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        (_("Activity"), {"fields": ("last_login",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "name", "usable_password", "password1", "password2"),
            },
        ),
    )
    list_display = ("email", "name", "is_staff", "is_validator", "is_active")
    list_filter = ("is_staff", "is_validator", "is_active")
    search_fields = ("email", "name")
    ordering = ("email",)

    @override
    def save_form(self, request: HttpRequest, form: Any, change: Any) -> Any:
        """On add, the user is created here by `create_user` rather than by the form, so that
        the rest of the admin's add view works on the saved user."""
        built = super().save_form(request, form, change)
        if change:
            return built
        # super() ran form.save(commit=False), which prepares form.save_m2m for save_related;
        # the add form has no many-to-many field, so that call writes nothing.
        return services.create_user(
            current_user(request),
            email=built.email,
            name=built.name,
            password=form.chosen_password(),
            flags=services.UserFlags(),
        )

    @override
    def save_model(self, request: HttpRequest, obj: User, form: Any, change: Any) -> None:
        """On change, the flags go through `set_user_flags` and the email address through
        `change_user_email`, each recording what changed, then the other fields are saved. An
        added user was saved by `create_user` in `save_form`. All these writes run in the
        transaction the admin opens for the whole view."""
        if change:
            actor = current_user(request)
            services.set_user_flags(actor, obj, services.UserFlags.of(obj))
            # The service normalises the address; keep its form for the save below.
            obj.email = services.change_user_email(actor, obj, obj.email).email
            super().save_model(request, obj, form, change)

    @override
    def save_related(self, request: HttpRequest, form: Any, formsets: Any, change: Any) -> None:
        """Groups and permissions go through their services first; the form's own many-to-many
        save that follows then finds nothing left to change."""
        if change:
            actor = current_user(request)
            services.set_user_groups(actor, form.instance, form.cleaned_data["groups"])
            services.set_user_permissions(
                actor, form.instance, form.cleaned_data["user_permissions"]
            )
        super().save_related(request, form, formsets, change)

    @override
    def user_change_password(
        self, request: HttpRequest, id: str, form_url: str = ""
    ) -> HttpResponse:
        """Django's view builds its form as `self.change_password_form(user, data)`, with no
        way to pass the acting user. A copy of this admin made for the one request carries a
        form bound to that user; setting the attribute on the shared admin would race between
        requests."""
        for_request = copy.copy(self)
        for_request.change_password_form = partial(UserAdminPasswordForm, current_user(request))
        return DjangoUserAdmin.user_change_password(for_request, request, id, form_url)

    @override
    def get_deleted_objects(self, objs: Any, request: HttpRequest) -> Any:
        """What deleting `objs` would delete, for the confirmation page of the delete view and
        the bulk delete action. Memberships, which their own admin may not delete, are removed
        here by `delete_user` with an event each; an organisation the deletion would leave
        without an active owner is listed as protected, which makes Django refuse it. The users
        are checked together, so that deleting all of an organisation's owners at once is
        refused here rather than by `delete_user` halfway through."""
        deleted, counts, perms_needed, protected = super().get_deleted_objects(objs, request)
        perms_needed.discard(Membership._meta.verbose_name)
        protected += [
            _("%(organisation)s would have no active owner left") % {"organisation": organisation}
            for organisation in organisations_only_owned_by(objs)
        ]
        return deleted, counts, perms_needed, protected

    @override
    def delete_model(self, request: HttpRequest, obj: User) -> None:
        services.delete_user(current_user(request), obj)

    @override
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        """The bulk delete action: each user through `delete_user`, all or none."""
        actor = current_user(request)
        with transaction.atomic():
            for user in queryset.order_by("pk"):
                services.delete_user(actor, user)


class SuperuserOnlyAdmin[M: Model](SuperuserChangesAdmin[M]):
    """Also viewing, for active superusers only: other staff get 403 on every page and action
    whatever Django permissions they hold."""

    @override
    def has_module_permission(self, request: HttpRequest) -> bool:
        return _is_active_superuser(request)

    @override
    def has_view_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return _is_active_superuser(request)


# Django's own Group admin let staff holding `auth.change_group` grant their own group every
# permission, unaudited. It is registered when `django.contrib.auth.admin` is imported,
# which the imports above do, so it can be replaced here.
admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(SuperuserOnlyAdmin[Group], DjangoGroupAdmin):
    @override
    def save_model(self, request: HttpRequest, obj: Group, form: Any, change: Any) -> None:
        """The name and the permissions go through `save_group`, which records the change; the
        form's own many-to-many save that follows then finds nothing left to change."""
        services.save_group(current_user(request), obj, form.cleaned_data["permissions"])

    @override
    def delete_model(self, request: HttpRequest, obj: Group) -> None:
        services.delete_group(current_user(request), obj)

    @override
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Group]) -> None:
        """The bulk delete action: each group through `delete_group`, all or none."""
        actor = current_user(request)
        with transaction.atomic():
            for group in queryset.order_by("pk"):
                services.delete_group(actor, group)


@admin.register(Organisation)
class OrganisationAdmin(ModelAdmin[Organisation]):
    list_display = ("name", "slug", "is_evaluation")
    search_fields = ("name", "slug")

    @override
    def save_model(self, request: HttpRequest, obj: Organisation, form: Any, change: Any) -> None:
        """`is_evaluation` goes through `set_organisation_evaluation`, which records the change;
        then the name and slug are saved."""
        services.set_organisation_evaluation(
            current_user(request), obj, is_evaluation=obj.is_evaluation
        )
        super().save_model(request, obj, form, change)

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_delete_permission(self, request: HttpRequest, _obj: Organisation | None = None) -> bool:
        return False


@admin.register(Membership)
class MembershipAdmin(ReadOnlyModelAdmin[Membership]):
    list_display = ("user", "organisation", "role")
    list_filter = ("role",)


@admin.register(ApiToken)
class ApiTokenAdmin(ReadOnlyModelAdmin[ApiToken], SuperuserOnlyAdmin[ApiToken]):
    """Every user's API tokens, for an active superuser to find and revoke. A token is never added,
    changed or deleted here, and its hash is never shown."""

    fields = (
        "name",
        "user",
        "organisation",
        "scopes",
        "created_at",
        "last_used_at",
        "revoked_at",
    )
    list_display = fields
    search_fields = ("name", "user__email")

    @admin.action(description=_("Revoke selected API tokens"))
    def revoke_selected(self, request: HttpRequest, queryset: QuerySet[ApiToken]) -> None:
        revoked = services.revoke_any_tokens(current_user(request), queryset)
        self.message_user(
            request,
            ngettext("%(count)d token was revoked.", "%(count)d tokens were revoked.", revoked)
            % {"count": revoked},
        )

    actions = (revoke_selected,)

    @override
    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest | None = None) -> bool:
        """Refuses a filter on the hash in the page's address: Django allows one on any column
        of the model, and `?token_hash__startswith=` would give the hash away digit by digit."""
        return not lookup.startswith("token_hash") and super().lookup_allowed(
            lookup, value, request
        )
