"""Base classes for every app's `admin`, `forms` and `views` modules, written once here.

django-stubs declares `ModelAdmin`, `ModelForm`, `FormView` and the auth admin's classes
generic, so mypy wants them subscripted (`ModelAdmin[Organisation]`); Django does not, so the
same subscript raises `TypeError` at run time. Each class below is, for mypy, the stubs'
generic class and, at run time, a subclass of Django's that accepts a subscript and ignores it.
Rejected: declaring `django-stubs-ext` as a run-time dependency to patch Django's classes at
start-up.

This module imports Django only, never a Kanon app, so that the apps below `web` in the app
table may import it (an import-linter contract keeps it so).
"""

from typing import TYPE_CHECKING, override

from django.contrib import admin
from django.contrib.auth import admin as auth_admin
from django.contrib.auth import forms as auth_forms
from django.db.models import Model
from django.forms import models as model_forms
from django.http import HttpRequest
from django.views import generic

__all__ = [
    "AdminPasswordChangeForm",
    "FormView",
    "ModelAdmin",
    "ModelForm",
    "ReadOnlyModelAdmin",
    "UserAdmin",
    "UserChangeForm",
]


def _subscriptable(cls: type) -> type:
    """A subclass of `cls` whose subscript returns the subclass itself."""
    return type(cls.__name__, (cls,), {"__class_getitem__": classmethod(lambda own, _item: own)})


if TYPE_CHECKING:
    from django.contrib.admin import ModelAdmin
    from django.contrib.auth.admin import UserAdmin
    from django.contrib.auth.forms import AdminPasswordChangeForm, UserChangeForm
    from django.forms import ModelForm
    from django.views.generic import FormView
else:
    ModelAdmin = _subscriptable(admin.ModelAdmin)
    UserAdmin = _subscriptable(auth_admin.UserAdmin)
    AdminPasswordChangeForm = _subscriptable(auth_forms.AdminPasswordChangeForm)
    UserChangeForm = _subscriptable(auth_forms.UserChangeForm)
    ModelForm = _subscriptable(model_forms.ModelForm)
    FormView = _subscriptable(generic.FormView)


class ReadOnlyModelAdmin[M: Model](ModelAdmin[M]):
    """An admin that lists and opens rows and refuses to add, change or delete one: for rows
    that change only through a service (memberships) or never (the audit log, decisions)."""

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False

    @override
    def has_delete_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False
