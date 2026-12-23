"""What every page's navigation needs to know about the user, asked of the one statement of
each rule rather than read from the raw flags in a template."""

from django.http import HttpRequest

from kanon.accounts.permissions import is_active_staff


def navigation(request: HttpRequest) -> dict[str, bool]:
    """Whether to link the staff pages (the model providers, which organisations share, and the
    locked logins): the same rule `StaffRequiredMixin` applies to them."""
    is_staff = is_active_staff(request.user)
    return {"may_configure_models": is_staff, "may_lift_lockouts": is_staff}
