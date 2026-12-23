"""Every route is public, for members or for staff, and behaves so.

The three lists below name every route Django would match, the admin's and the API's included.
A route in none of them fails `test_every_route_is_in_exactly_one_list`: decide who a new route
is for, and add it. Each sweep then asks for every route, with each of `METHODS`, for a real
object of one organisation (`tests/security/world.py`), as one actor.
"""

import re
from collections.abc import Callable
from dataclasses import replace
from inspect import getclosurevars

import pytest
from django.http.response import HttpResponseBase
from django.urls import resolve

from kanon.accounts.permissions import Role, Scope
from kanon.config.api import api
from tests.factories import make_organisation
from tests.security.world import METHODS, Actor, World, build_world, member, routes

# What a visitor who is not logged in gets, for GET and for POST. Any other method of `METHODS`
# gets a 405, or what POST gets (`answers_as_listed`).
PUBLIC = {
    "": (200, 405),
    "healthz": (200, 405),
    "accounts/login/": (200, 200),
    "accounts/logout/": (405, 302),
    "admin/login/": (200, 200),
    "admin/logout/": (302, 302),
    # Only a redirect to the own-password page, which is for logged-in users.
    "admin/password_change/": (302, 302),
    # Not a page: django-ninja's placeholder for the API's address, a 404 for everyone.
    "api/v1/": (404, 404),
}

# What a viewer of the organisation gets, for GET and for POST with nothing filled in (`POSTED`
# aside). A 403 is a capability that viewers lack; a 302 is an action done, or a form sent back.
AUTHENTICATED = {
    "accounts/password/": (200, 200),
    "accounts/organisations/": (200, 405),
    "accounts/organisations/<uuid:organisation_id>/switch/": (405, 302),
    "accounts/members/": (200, 405),
    "accounts/members/add/": (403, 403),
    "accounts/members/<uuid:membership_id>/role/": (403, 403),
    "accounts/members/<uuid:membership_id>/remove/": (403, 403),
    "accounts/tokens/": (200, 405),
    "accounts/tokens/new/": (405, 302),
    "accounts/tokens/<uuid:token_id>/revoke/": (405, 404),
    "documents/": (200, 405),
    "documents/upload/": (403, 403),
    "documents/<uuid:document_id>/": (200, 405),
    "documents/<uuid:document_id>/ingestion/": (200, 405),
    "documents/<uuid:document_id>/retry/": (403, 403),
    "documents/<uuid:document_id>/download/": (200, 405),
    "documents/<uuid:document_id>/delete/": (403, 403),
    "catalogue/": (200, 405),
    "catalogue/browse/<str:framework>/<str:version>/": (200, 405),
    "runs/": (200, 405),
    "runs/start/": (403, 403),
    "runs/documents/<uuid:document_id>/embed-again/": (403, 403),
    "runs/<uuid:run_id>/": (200, 405),
    "runs/<uuid:run_id>/requirements/<str:key>/": (200, 405),
    "runs/<uuid:run_id>/requirements/<str:key>/review/": (200, 405),
    "runs/<uuid:run_id>/requirements/<str:key>/reject-remaining/": (403, 403),
    "runs/<uuid:run_id>/requirements/<str:key>/add/": (403, 403),
    "runs/<uuid:run_id>/proposals/<int:proposal_id>/decide/": (403, 403),
    "runs/<uuid:run_id>/proposals/<int:proposal_id>/rationale/": (200, 405),
    "runs/<uuid:run_id>/proposals/<int:proposal_id>/explain/": (403, 403),
    "reports/runs/<uuid:run_id>/": (200, 405),
    "reports/runs/<uuid:run_id>/generate/": (403, 403),
    "reports/<uuid:report_id>/ask-for-pdf/": (403, 403),
    "reports/<uuid:report_id>/<str:report_format>/": (200, 405),
    "evaluation/gold-sets/": (200, 405),
    "evaluation/gold-sets/create/": (403, 403),
    "evaluation/gold-sets/import/": (403, 403),
    "evaluation/gold-sets/<uuid:gold_set_id>/": (200, 405),
    "evaluation/gold-sets/<uuid:gold_set_id>/requirements/<str:key>/documents/"
    "<uuid:document_id>/": (403, 403),
    "evaluation/gold-sets/<uuid:gold_set_id>/freeze/": (403, 403),
    "evaluation/gold-sets/<uuid:gold_set_id>/export/": (200, 405),
    "evaluation/gold-sets/<uuid:gold_set_id>/evaluations/": (200, 403),
    "evaluation/gold-sets/<uuid:gold_set_id>/evaluations/compare/": (200, 405),
    "evaluation/gold-sets/<uuid:gold_set_id>/evaluations/<uuid:run_id>/": (200, 405),
    "evaluation/gold-sets/<uuid:gold_set_id>/evaluations/<uuid:run_id>/floor/": (405, 403),
    "api/v1/whoami": (200, 405),
    "api/v1/catalogue/versions": (200, 405),
    "api/v1/catalogue/versions/<framework>/<version>": (200, 405),
    "api/v1/catalogue/versions/<framework>/<version>/validation": (200, 405),
    "api/v1/reports/<uuidstr:public_id>": (200, 405),
    "api/v1/evaluation/gold-sets/<uuidstr:public_id>/runs": (405, 403),
    "api/v1/evaluation/runs/<uuidstr:public_id>": (200, 405),
}

# What the admin offers for each model, and whether anyone at all may use it to add or delete.
_ADMIN_PAGES = ("", "<path:object_id>/", "<path:object_id>/change/", "<path:object_id>/history/")
_ADMIN_CHANGES = ("add/", "<path:object_id>/delete/")
ADMIN_WITH_CHANGES = ("accounts/user", "auth/group")
ADMIN_WITHOUT_CHANGES = (
    "accounts/organisation",
    "accounts/membership",
    "accounts/apitoken",
    "procrastinate/procrastinatejob",
    "audit/auditevent",
    "catalogue/catalogueversion",
    "catalogue/nationallayerversion",
    "catalogue/source",
    "catalogue/requirement",
    "catalogue/evidenceexample",
    "catalogue/nationalprovision",
    "catalogue/validationdecision",
    "ai/provider",
    "ai/modelprofile",
)
REFUSED_TO_EVERYONE = {
    *(f"admin/{model}/{page}" for model in ADMIN_WITHOUT_CHANGES for page in _ADMIN_CHANGES),
    # No admin field uses it, and no model has a page of its own to view on the site.
    "admin/autocomplete/",
    "admin/r/<path:content_type_id>/<path:object_id>/",
    r"admin/(?P<url>.*)$",
}
CREATE_ORGANISATION = "accounts/organisations/new/"
STAFF = {
    CREATE_ORGANISATION,
    "accounts/lockouts/",
    "accounts/lockouts/lift/",
    "models/",
    "models/providers/",
    "models/providers/add/",
    "models/providers/<uuid:provider_id>/edit/",
    "models/providers/<uuid:provider_id>/region/",
    "models/providers/<uuid:provider_id>/enable/",
    "models/providers/<uuid:provider_id>/disable/",
    "models/profiles/",
    "models/profiles/add/",
    "models/profiles/<uuid:profile_id>/test/",
    "models/profiles/<uuid:profile_id>/activate/",
    "models/profiles/<uuid:profile_id>/deactivate/",
    "catalogue/validation/",
    "catalogue/validation/<str:framework>/<str:version>/",
    "catalogue/validation/<str:framework>/<str:version>/publish/",
    "catalogue/validation/<str:framework>/<str:version>/layers/<str:member_state>/<str:layer>/publish/",
    "catalogue/validation/<str:framework>/<str:version>/withdraw/",
    "catalogue/validation/<str:framework>/<str:version>/layers/<str:member_state>/<str:layer>/withdraw/",
    "catalogue/validation/<str:framework>/<str:version>/layers/<str:member_state>/<str:layer>/provisions/<str:key>/",
    "catalogue/validation/<str:framework>/<str:version>/<slug:kind>/<str:key>/",
    "api/v1/openapi.json",
    "api/v1/docs",
    "api/v1/catalogue/bundles",
    "admin/",
    "admin/password_change/done/",
    "admin/jsi18n/",
    "admin/accounts/user/<id>/password/",
    r"admin/^(?P<app_label>accounts|auth|procrastinate|audit|catalogue|ai)/$",
    *(
        f"admin/{model}/{page}"
        for model in ADMIN_WITH_CHANGES + ADMIN_WITHOUT_CHANGES
        for page in _ADMIN_PAGES
    ),
    *(f"admin/{model}/{page}" for model in ADMIN_WITH_CHANGES for page in _ADMIN_CHANGES),
    *REFUSED_TO_EVERYONE,
}

# What is posted where an empty form is sent back before the object is looked up, or the change
# made.
POSTED = {
    "accounts/members/<uuid:membership_id>/role/": {"role": "viewer"},
    CREATE_ORGANISATION: {"name": "New", "slug": "new"},
}

# The parameters that name an object of one organisation or of one user. The others name the
# catalogue, which every user may read, or a model provider, which only staff reach.
PRIVATE_PARAMETERS = re.compile(
    "<[a-z]+:(organisation_id|membership_id|token_id|document_id|run_id|proposal_id|report_id"
    "|gold_set_id|public_id)>"
)
# Only the token's own user reaches it here; a superuser revokes anyone's in the admin.
OTHERS_TOKEN = "accounts/tokens/<uuid:token_id>/revoke/"  # noqa: S105 -- a route, not a secret
LOGIN_PAGES = ("/accounts/login/", "/admin/login/")
MEMBER_SCOPES = (Scope.CATALOGUE_READ, Scope.REPORTS_READ, Scope.EVALUATION_RUN)
# What the content security policy would refuse to run or apply: a script in the page itself
# (one of JSON is data), a style element or attribute, an event handler attribute.
# The job pages of Procrastinate's admin set a margin and a list style inline. The policy drops
# both, and the pages read the same.
STYLED_BY_PROCRASTINATE = {
    "admin/procrastinate/procrastinatejob/",
    "admin/procrastinate/procrastinatejob/<path:object_id>/change/",
}
INLINE_CODE = re.compile(
    r"<script(?![^>]*\s(?:src=|type=\"application/json\"))|<style|<[^>]*\s(?:style|on[a-z]+)=",
    re.IGNORECASE,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_models")]


def misplaced(found: list[str]) -> set[str]:
    """The routes that are in no list, or in more than one; and the listed ones that are gone."""
    lists = (PUBLIC.keys(), AUTHENTICATED.keys(), STAFF)
    listed = [route for each in lists for route in each]
    return {route for route in {*found, *listed} if listed.count(route) != 1 or route not in found}


def answers(actor: Actor, world: World, route: str) -> list[HttpResponseBase]:
    return [actor.ask(method, world.path(route), POSTED.get(route)) for method in METHODS]


def statuses(actor: Actor, world: World, route: str) -> tuple[int, ...]:
    return tuple(answer.status_code for answer in answers(actor, world, route))


def answers_as_listed(actor: Actor, world: World, route: str, listed: tuple[int, int]) -> bool:
    """Whether GET and POST are answered as the list says, and every other method with a 405 or
    as POST is: a form page of Django's takes PUT for POST."""
    get, post, *others = statuses(actor, world, route)
    return (get, post) == listed and set(others) <= {405, post}


def reached_without_login(world: World) -> list[str]:
    visitor = Actor()
    return [
        route
        for route in [*AUTHENTICATED, *STAFF]
        if not refuses(answers(visitor, world, route), asked_to_log_in)
    ]


def not_asked_for(actor: Actor, world: World, route: str) -> set[str]:
    """The methods the route accepts and no sweep asks for, as it answers one it does not know.
    A route that accepts even that one treats every method alike. Django answers HEAD as GET, and
    OPTIONS with the methods; a route of the API does neither by itself."""
    allowed = actor.ask("UNKNOWN", world.path(route)).get("Allow", "")
    of_django = set() if route.startswith("api/") else {"HEAD", "OPTIONS"}
    return set(filter(None, allowed.split(", "))) - {*METHODS} - of_django


def with_every_right(world: World) -> Actor:
    rights = {"is_staff": True, "is_superuser": True, "is_validator": True}
    return member(world.organisation, Role.OWNER, Scope, **rights)


def asked_to_log_in(answer: HttpResponseBase) -> bool:
    return answer.status_code == 401 or (
        answer.status_code == 302 and answer["Location"].startswith(LOGIN_PAGES)
    )


def is_not_found(answer: HttpResponseBase) -> bool:
    return answer.status_code == 404


def is_for_staff_only(answer: HttpResponseBase) -> bool:
    return answer.status_code == 403 or asked_to_log_in(answer)


def is_refused_as_forged(answer: HttpResponseBase) -> bool:
    return answer.status_code == 403 and "CSRF verification failed" in text_of(answer)


def is_page(answer: HttpResponseBase) -> bool:
    return answer.get("Content-Type", "").startswith("text/html")


def refuses(given: list[HttpResponseBase], is_refusal: Callable[[HttpResponseBase], bool]) -> bool:
    """Whether every method the route has is refused so, and it has one."""
    of_methods = [answer for answer in given if answer.status_code != 405]
    return bool(of_methods) and all(map(is_refusal, of_methods))


def text_of(answer: HttpResponseBase) -> str:
    return answer.getvalue().decode(errors="replace")


def test_every_route_is_in_exactly_one_list() -> None:
    assert misplaced(routes()) == set()


def test_a_new_route_in_no_list_is_reported() -> None:
    assert misplaced([*routes(), "documents/new/"]) == {"documents/new/"}


def test_an_anonymous_visitor_reaches_the_public_routes_only() -> None:
    world = build_world()

    assert [
        route
        for route, listed in PUBLIC.items()
        if not answers_as_listed(Actor(), world, route, listed)
    ] == []
    assert reached_without_login(world) == []


def test_an_operation_with_another_method_on_a_listed_route_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    route = "api/v1/reports/<uuidstr:public_id>"
    # The API's routes are closures over the object that holds their operations.
    path_view = getclosurevars(resolve(world.path(route)).func).nonlocals["self"]
    monkeypatch.setattr(path_view, "operations", list(path_view.operations))

    for method in ("DELETE", "PURGE"):
        operation = path_view.add_operation("", [method], lambda request: request.method, auth=None)
        operation.api = api

    assert reached_without_login(world) == [route]
    assert not_asked_for(with_every_right(world), world, route) == {"PURGE"}


def test_the_sweeps_ask_for_every_method_a_route_accepts() -> None:
    world = build_world()
    person = with_every_right(world)

    missed = {
        route: methods
        for route in [*PUBLIC, *AUTHENTICATED, *STAFF]
        if (methods := not_asked_for(person, world, route))
    }

    assert missed == {}


def test_a_form_sent_by_another_site_is_refused_on_every_route() -> None:
    """With the session cookie of a person who may do everything, and without the token of
    Kanon's own forms. The API takes no cookie for a login, so there the answer is a 401."""
    world = build_world()
    person = replace(with_every_right(world), token="", checks_csrf=True)

    answered = {
        route
        for route in [*PUBLIC, *AUTHENTICATED, *STAFF]
        for answer in answers(person, world, route)[1:]
        if not (
            is_refused_as_forged(answer)
            or (route.startswith("api/") and answer.status_code in {401, 404, 405})
        )
    }

    assert answered == set()


def test_an_owner_of_another_organisation_reaches_nothing_of_this_one() -> None:
    world = build_world()
    elsewhere = make_organisation("Another organisation", is_evaluation=True)
    stranger = member(elsewhere, Role.OWNER, MEMBER_SCOPES)

    reached, leaked = [], []
    for route in [*PUBLIC, *AUTHENTICATED, *STAFF]:
        given = answers(stranger, world, route)
        if PRIVATE_PARAMETERS.search(route) and not refuses(given, is_not_found):
            reached.append(route)
        if any(word in text_of(answer) for word in world.private_words() for answer in given):
            leaked.append(route)

    assert reached == []
    assert leaked == []


def test_a_viewer_reads_and_does_no_more() -> None:
    world = build_world()
    viewer = member(world.organisation, Role.VIEWER, MEMBER_SCOPES)

    assert [
        route
        for route, listed in AUTHENTICATED.items()
        if not answers_as_listed(viewer, world, route, listed)
    ] == []


def test_nobody_but_staff_reaches_a_staff_route() -> None:
    world = build_world()
    owner = member(world.organisation, Role.OWNER, MEMBER_SCOPES)

    reached = [
        route for route in STAFF if not refuses(answers(owner, world, route), is_for_staff_only)
    ]

    assert reached == []


def test_every_route_answers_the_person_it_is_for_and_no_page_needs_inline_code() -> None:
    """The control of the sweeps above: a refusal there is a refusal of the actor, not a wrong
    address or a missing object. The person holds every right."""
    world = build_world()
    person = with_every_right(world)

    unreachable, inline = [], []
    for route in [*AUTHENTICATED, *STAFF]:
        given = answers(person, world, route)
        if refuses(given, lambda answer: is_not_found(answer) or is_for_staff_only(answer)):
            unreachable.append(route)
        if any(is_page(answer) and INLINE_CODE.search(text_of(answer)) for answer in given):
            inline.append(route)

    assert set(unreachable) == {*REFUSED_TO_EVERYONE, OTHERS_TOKEN}
    assert set(inline) == STYLED_BY_PROCRASTINATE
