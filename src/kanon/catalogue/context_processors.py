"""What every page's navigation needs to know about the catalogue. The validator rule is the
catalogue's own (`permissions.is_catalogue_validator`), and `web`, below `catalogue` in the app
table, cannot ask it, so the catalogue answers for its own link."""

from django.http import HttpRequest

from kanon.accounts.models import User
from kanon.catalogue.permissions import is_catalogue_validator


def catalogue_navigation(request: HttpRequest) -> dict[str, bool]:
    """Whether to link the validation pages: the same rule `ValidatorRequiredMixin` applies."""
    user = request.user
    return {"may_validate_catalogue": isinstance(user, User) and is_catalogue_validator(user)}
