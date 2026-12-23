"""Every audit event says where it came from: web, api, cli or worker."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import Client

from kanon.accounts.permissions import Scope
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.audit.errors import UndeclaredOriginError
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin, current_origin, declared_origin
from kanon.documents.management.commands import reingest
from kanon.documents.tasks import ingest_document
from kanon_catalogue.bundle import pack
from tests.factories import make_api_token, make_organisation, make_user
from tests.kanon_catalogue.fixture_bundle import MINIMAL


@pytest.mark.django_db
@pytest.mark.undeclared_origin
def test_an_event_with_no_origin_declared_is_refused() -> None:
    organisation = make_organisation()

    with pytest.raises(UndeclaredOriginError):
        audit.record(None, "test.recorded", organisation, {}, organisation)

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
@pytest.mark.undeclared_origin
def test_an_inner_declaration_holds_inside_and_the_outer_one_after() -> None:
    organisation = make_organisation()

    with declared_origin(Origin.WEB):
        with declared_origin(Origin.API):
            inner = audit.record(None, "test.recorded", organisation, {}, organisation)
        outer = audit.record(None, "test.recorded", organisation, {}, organisation)
    assert current_origin() is None

    assert (inner.origin, outer.origin) == (Origin.API, Origin.WEB)


@pytest.mark.django_db
def test_the_database_refuses_an_origin_outside_the_four() -> None:
    organisation = make_organisation()
    event = audit.record(None, "test.recorded", organisation, {}, organisation)

    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO audit_auditevent (action, target_type, target_id, data, origin, "
            "created_at) SELECT action, target_type, target_id, data, 'shell', created_at "
            "FROM audit_auditevent WHERE id = %s",
            [event.pk],
        )


@pytest.mark.django_db
def test_a_change_made_in_a_browser_session_has_origin_web(client: Client) -> None:
    client.force_login(make_user(is_staff=True, is_superuser=True))

    client.post(
        "/admin/accounts/user/add/",
        {"email": "new.person@example.org", "name": "", "usable_password": "false"},
    )

    assert AuditEvent.objects.get(action=actions.USER_CREATED).origin == Origin.WEB


@pytest.mark.django_db
def test_a_change_made_with_an_api_token_has_origin_api(client: Client) -> None:
    issued = make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_WRITE])

    response = client.post(
        "/api/v1/catalogue/bundles",
        pack(MINIMAL),
        content_type="application/gzip",
        headers={"Authorization": f"Bearer {issued.plaintext}"},
    )

    assert response.status_code == 201
    event = AuditEvent.objects.get(action=actions.CATALOGUE_VERSION_IMPORTED)
    assert (event.actor, event.origin) == (issued.token.user, Origin.API)


@pytest.mark.django_db
def test_the_reingest_command_runs_with_origin_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Origin | None] = []

    def recording(_slug: str) -> int:
        seen.append(current_origin())
        return 0

    monkeypatch.setattr(reingest, "reingest_organisation", recording)
    call_command("reingest", "--organisation", "any", stdout=StringIO())

    assert seen == [Origin.CLI]


@pytest.mark.django_db
def test_the_ingestion_task_runs_with_origin_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Origin | None] = []

    def recording(_document_id: int, _organisation_id: int) -> None:
        seen.append(current_origin())

    monkeypatch.setattr("kanon.documents.tasks.ingest", recording)
    ingest_document(document_id=1, organisation_id=1)

    assert seen == [Origin.WORKER]
