"""One organisation with an object behind every route, and the actors that ask for them.

Used by the route sweep (`test_routes.py`). The objects are made through the services, so that
every page shows what it would in use.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie

from django.apps import apps
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.http.response import HttpResponseBase
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver

from kanon.accounts.models import Membership, Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.ai.models import ModelProfile
from kanon.catalogue.models import NationalLayerVersion, NationalProvision, RecordType, Verdict
from kanon.documents.models import Document
from kanon.evaluation.selectors import pairs_of
from kanon.matching.models import AssessmentRun, Proposal
from kanon.matching.services.assess import assess
from kanon.reports.services import generate
from tests.evaluation.test_runner import VISITORS, evaluated, frozen_set
from tests.factories import (
    logged_in_member,
    make_api_token,
    make_run,
    make_validation_decision,
)

PRIVATE_NAME = "Only for its own members"
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_PARAMETER = re.compile(r"<(?:\w+:)?(\w+)>")
# The two routes Django writes as regular expressions, as path patterns.
_AS_PATHS = {
    r"admin/^(?P<app_label>accounts|auth|procrastinate|audit|catalogue|ai)/$": "admin/accounts/",
    r"admin/(?P<url>.*)$": "admin/no-such-page/",
}


def routes() -> list[str]:
    """Every route Django would match, the admin's and the API's included, as its pattern."""
    return list(_walk(get_resolver().url_patterns, ""))


def _walk(patterns: list[URLPattern | URLResolver], prefix: str) -> Iterator[str]:
    for entry in patterns:
        route = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            yield from _walk(entry.url_patterns, route)
        else:
            yield route


@dataclass(frozen=True)
class Actor:
    """Who asks: a browser session, by its cookie, and an API token. Either may be absent.
    `Client` leaves out the check for forged requests, unless `checks_csrf`."""

    cookies: str = ""
    token: str = ""
    checks_csrf: bool = False

    def ask(self, method: str, path: str, posted: dict[str, str] | None = None) -> HttpResponseBase:
        """The answer to one request, whose changes are undone, so that each request of a sweep
        finds the same objects and the same session."""
        client = Client(enforce_csrf_checks=self.checks_csrf)
        client.cookies = SimpleCookie(self.cookies)
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        with transaction.atomic():
            response = (
                client.post(path, posted, headers=headers)
                if method == "POST"
                else client.generic(method, path, headers=headers)
            )
            transaction.set_rollback(True)
        return response


@dataclass(frozen=True)
class World:
    """The organisation's objects by the parameter that names them in a route. The first entry
    whose beginning is the route's, and whose parameter is the one asked for, holds."""

    organisation: Organisation
    owner: User
    objects: list[tuple[str, str, str]]

    def path(self, route: str) -> str:
        """The address of the organisation's object behind the route."""
        pattern = _AS_PATHS.get(route, route)
        path = "/" + _PARAMETER.sub(lambda match: self._value(route, match[1]), pattern)
        if route.endswith("/compare/"):
            run_id = self._value(route, "run_id")
            return f"{path}?first={run_id}&second={run_id}"
        return path

    def _value(self, route: str, parameter: str) -> str:
        if parameter in {"id", "object_id"} and not route.startswith("admin/r/"):
            app_label, model = route.split("/")[1:3]
            return str(apps.get_model(app_label, model)._base_manager.latest("pk").pk)
        return next(
            value
            for beginning, name, value in self.objects
            if name == parameter and route.startswith(beginning)
        )

    def private_words(self) -> list[str]:
        """What no answer to a stranger may hold: the names of the objects, the text of a passage
        and the owner's address."""
        return [PRIVATE_NAME, "Example gold set", VISITORS, self.owner.email]


def build_world() -> World:
    """An evaluation organisation, so that the evaluation pages exist for it, with everything a
    route can name. Needs the fake models."""
    gold_set, owner = frozen_set()
    organisation = gold_set.organisation
    Organisation.objects.update(name=PRIVATE_NAME)
    Document.all_organisations.update(title=PRIVATE_NAME)
    evaluation = evaluated(gold_set, owner)
    pair = pairs_of(gold_set)[0]
    document = pair.document.document
    version = gold_set.catalogue_version
    layer = NationalLayerVersion.objects.filter(catalogue_version=version).earliest("pk")
    provision = NationalProvision.objects.filter(layer_version=layer).earliest("pk")
    run = make_run(owner, version, [document], [layer.member_state])
    assess(run.pk, organisation.pk)
    AssessmentRun.all_organisations.update(name=PRIVATE_NAME)
    run.refresh_from_db()
    report = generate(run, owner)
    token = make_api_token(owner, [Scope.REPORTS_READ], organisation).token
    make_validation_decision(pair.requirement, Verdict.ACCEPTED)
    Group.objects.create(name="Example group")
    profile = ModelProfile.objects.filter(is_active=True).earliest("pk")
    layer_routes = "catalogue/validation/<str:framework>/<str:version>/layers/"
    objects = [
        ("", "organisation_id", organisation.public_id),
        ("", "membership_id", Membership.objects.get(user=owner).public_id),
        ("", "token_id", token.public_id),
        ("", "document_id", document.public_id),
        ("", "gold_set_id", gold_set.public_id),
        ("evaluation/", "run_id", evaluation.public_id),
        ("", "run_id", run.public_id),
        ("", "proposal_id", Proposal.all_organisations.filter(run=run).earliest("pk").pk),
        ("", "report_id", report.public_id),
        ("", "report_format", "json"),
        ("api/v1/reports/", "public_id", report.public_id),
        ("api/v1/evaluation/gold-sets/", "public_id", gold_set.public_id),
        ("api/v1/evaluation/runs/", "public_id", evaluation.public_id),
        ("", "framework", version.framework),
        ("", "version", version.version),
        ("", "member_state", layer.member_state),
        ("", "layer", layer.version),
        ("", "kind", RecordType.REQUIREMENT),
        (layer_routes, "key", provision.key),
        ("", "key", pair.requirement.key),
        ("", "provider_id", profile.provider.public_id),
        ("", "profile_id", profile.public_id),
        ("admin/r/", "object_id", owner.pk),
        ("", "content_type_id", ContentType.objects.get_for_model(User).pk),
    ]
    return World(organisation, owner, [(at, name, str(value)) for at, name, value in objects])


def member(organisation: Organisation, role: Role, scopes: Iterable[Scope], **flags: bool) -> Actor:
    """A new member of the organisation, logged in with it as the current one, and a token of
    theirs bound to it."""
    client = Client()
    user = logged_in_member(client, organisation, role)
    User.objects.filter(pk=user.pk).update(**flags)
    user.refresh_from_db()
    token = make_api_token(user, scopes, organisation).plaintext
    return Actor(client.cookies.output(header="", sep=";"), token)
