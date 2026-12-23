"""The `NinjaAPI` served at `/api/v1/` and its routes."""

from collections.abc import Callable
from functools import wraps
from typing import Any
from uuid import UUID

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest
from ninja import NinjaAPI, Schema

import kanon
from kanon.api.auth import BearerTokenAuth, identity
from kanon.api.errors import install_error_handlers
from kanon.audit.origins import Origin, declared_origin


def build_api(urls_namespace: str) -> NinjaAPI:
    """A `NinjaAPI` with Kanon's authentication, error shape and staff-only documentation.

    Every route needs a bearer token unless it says otherwise, and runs with the audit origin `api`
    declared. The OpenAPI schema and its documentation page are for logged-in staff only; the page
    is served from django-ninja's own static files, never a CDN (docs/ARCHITECTURE.md
    constraint 10), because `ninja` is installed as a Django app.
    """
    api = NinjaAPI(
        title="Kanon API",
        version="1",
        description=f"Kanon {kanon.__version__}",
        urls_namespace=urls_namespace,
        auth=BearerTokenAuth(),
        docs_decorator=staff_member_required,
    )
    install_error_handlers(api)
    # Applied to every operation, those of routers added later included.
    api.add_decorator(_declaring_api_origin)
    return api


def _declaring_api_origin(run: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an operation so that whatever it records has origin `api` (`kanon.audit.origins`)."""

    @wraps(run)
    def declared(*args: Any, **kwargs: Any) -> Any:
        with declared_origin(Origin.API):
            return run(*args, **kwargs)

    return declared


api = build_api("api")


class UserOut(Schema):
    public_id: UUID
    email: str
    name: str


class OrganisationOut(Schema):
    public_id: UUID
    name: str
    slug: str


class WhoAmIOut(Schema):
    user: UserOut
    organisation: OrganisationOut | None
    scopes: list[str]


@api.get("/whoami", response=WhoAmIOut, summary="The user, organisation and scopes of a token")
def whoami(request: HttpRequest) -> WhoAmIOut:
    resolved = identity(request)
    organisation = resolved.organisation
    return WhoAmIOut(
        user=UserOut.model_validate(resolved.user, from_attributes=True),
        organisation=(
            None
            if organisation is None
            else OrganisationOut.model_validate(organisation, from_attributes=True)
        ),
        scopes=sorted(resolved.scopes),
    )
