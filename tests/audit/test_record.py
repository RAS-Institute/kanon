"""The audit log: written through `record`, refused any change at the database."""

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client

from kanon.accounts.permissions import Role
from kanon.audit import services as audit
from kanon.audit.banned_keys import BANNED_KEYS
from kanon.audit.errors import BannedAuditKeyError
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin, declared_origin
from tests.factories import make_membership, make_organisation, make_user


def make_event() -> AuditEvent:
    organisation = make_organisation()
    actor = make_user()
    membership = make_membership(actor, organisation, Role.OWNER)
    return audit.record(actor, "test.recorded", membership, {"role": "owner"}, organisation)


@pytest.mark.django_db
def test_record_stores_who_did_what_to_which_row() -> None:
    organisation = make_organisation()
    actor = make_user()
    membership = make_membership(actor, organisation, Role.OWNER)

    event = audit.record(actor, "test.recorded", membership, {"role": "owner"}, organisation)

    stored = AuditEvent.objects.get(pk=event.pk)
    assert (stored.actor, stored.organisation, stored.action) == (
        actor,
        organisation,
        "test.recorded",
    )
    assert (stored.target_type, stored.target_id) == ("accounts.membership", str(membership.pk))
    assert stored.data == {"role": "owner"}


@pytest.mark.django_db
def test_updating_an_audit_event_fails_at_the_database() -> None:
    event = make_event()

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        AuditEvent.objects.filter(pk=event.pk).update(action="test.rewritten")

    assert AuditEvent.objects.get(pk=event.pk).action == "test.recorded"


@pytest.mark.django_db
def test_deleting_an_audit_event_fails_at_the_database() -> None:
    event = make_event()

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        AuditEvent.objects.filter(pk=event.pk).delete()

    assert AuditEvent.objects.filter(pk=event.pk).exists()


@pytest.mark.usefixtures("committed_db")
def test_truncating_the_audit_log_fails_at_the_database() -> None:
    # Outside the test transaction: inside it, TRUNCATE fails anyway on the foreign keys'
    # pending deferred checks, and this test would pass without the trigger.
    event = make_event()

    with pytest.raises(DatabaseError, match="append-only"), connection.cursor() as cursor:
        cursor.execute("TRUNCATE audit_auditevent")

    assert AuditEvent.objects.filter(pk=event.pk).exists()


@pytest.mark.django_db
def test_the_truncate_trigger_migration_reverses_and_reapplies() -> None:
    executor = MigrationExecutor(connection)

    executor.migrate([("audit", "0002_append_only_trigger")])
    without = truncate_triggers()
    executor.loader.build_graph()
    executor.migrate([("audit", "0003_refuse_truncate")])

    assert (without, truncate_triggers()) == ([], ["audit_auditevent_refuse_truncate"])


def truncate_triggers() -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger"
            " WHERE tgrelid = 'audit_auditevent'::regclass AND tgname LIKE '%%truncate%%'"
        )
        return [name for (name,) in cursor.fetchall()]


@pytest.mark.django_db
def test_the_trigger_migration_reverses_and_reapplies() -> None:
    event = make_event()
    executor = MigrationExecutor(connection)
    # Checks the new row's deferred foreign keys now: PostgreSQL refuses to alter a table with
    # trigger events still pending, and reversing migration 0004 alters it.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    executor.migrate([("audit", "0001_initial")])
    AuditEvent.objects.filter(pk=event.pk).update(action="test.rewritten")
    executor.loader.build_graph()
    executor.migrate([("audit", "0002_append_only_trigger")])

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        AuditEvent.objects.filter(pk=event.pk).update(action="test.rewritten.again")
    # Only the action is read: the table has no origin column until migration 0004 is back.
    stored = AuditEvent.objects.filter(pk=event.pk).values_list("action", flat=True).get()
    assert stored == "test.rewritten"


@pytest.mark.django_db
@pytest.mark.parametrize("key", sorted(BANNED_KEYS))
@pytest.mark.parametrize(
    "shape",
    [
        lambda key: {key: "x"},
        lambda key: {"outer": {key: "x"}},
        lambda key: {"items": [{key: "x"}]},
    ],
    ids=["top level", "nested", "in a list"],
)
def test_a_banned_key_in_data_is_rejected(key: str, shape: object) -> None:
    organisation = make_organisation()
    assert callable(shape)

    with pytest.raises(BannedAuditKeyError) as refusal:
        audit.record(None, "test.recorded", organisation, shape(key), organisation)

    assert refusal.value.key == key

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_can_read_audit_events_in_the_admin_but_not_change_them(client: Client) -> None:
    event = make_event()
    client.force_login(make_user(is_staff=True, is_superuser=True))

    assert client.get("/admin/audit/auditevent/").status_code == 200
    assert client.get(f"/admin/audit/auditevent/{event.pk}/change/").status_code == 200
    assert client.get("/admin/audit/auditevent/add/").status_code == 403
    assert client.get(f"/admin/audit/auditevent/{event.pk}/delete/").status_code == 403
    client.post(f"/admin/audit/auditevent/{event.pk}/change/", {"action": "test.rewritten"})
    assert AuditEvent.objects.get(pk=event.pk).action == "test.recorded"


@pytest.mark.django_db
def test_the_audit_admin_lists_and_filters_events_by_origin(client: Client) -> None:
    organisation = make_organisation()
    audit.record(None, "test.at_the_command_line", organisation, {}, organisation)
    with declared_origin(Origin.WORKER):
        audit.record(None, "test.by_the_system", organisation, {}, organisation)
    client.force_login(make_user(is_staff=True, is_superuser=True))

    listed = client.get("/admin/audit/auditevent/")
    filtered = client.get("/admin/audit/auditevent/?origin__exact=worker")

    assert "column-origin" in listed.content.decode()
    assert [event.action for event in filtered.context["cl"].result_list] == ["test.by_the_system"]
