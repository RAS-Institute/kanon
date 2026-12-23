"""How a page reports a posted form that does not validate: the one statement of it.

A form posted from a page that the view then redirects back to (a button on a list, a decision
on a record) cannot show its errors beside its fields, so they are shown as one error message
on the page the user returns to. A form on a page of its own re-renders with its errors instead,
as Django's `FormView` does.
"""

from django import forms
from django.contrib import messages
from django.http import HttpRequest
from django.utils.translation import gettext as _


def posted_form_is_valid(request: HttpRequest, form: forms.BaseForm) -> bool:
    """Whether the posted form validates. When it does not, its errors are added to the user's
    messages, and the caller redirects to the page the form was posted from."""
    if form.is_valid():
        return True
    messages.error(
        request, _("The form was not accepted: %(errors)s") % {"errors": form.errors.as_text()}
    )
    return False
