"""Creating users and changing their access flags: superusers only, and each change audited."""

import importlib

import pytest
from django.apps import apps as django_apps
from django.db import IntegrityError, connection, transaction

from kanon.accounts import services
from kanon.accounts.errors import (
    EmailInUseError,
    SuperuserRequiredError,
    WeakPasswordError,
)
from kanon.accounts.models import User
from kanon.accounts.services import UserFlags
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin, declared_origin
from tests.factories import TEST_PASSWORD, make_superuser, make_user


@pytest.mark.django_db
def test_a_superuser_creates_a_user_and_one_event_names_them_without_the_password() -> None:
    staff = make_superuser()

    user = services.create_user(
        staff,
        email="Person@Example.org",
        name="A Person",
        password=TEST_PASSWORD,
        flags=UserFlags(is_validator=True),
    )

    assert user.check_password(TEST_PASSWORD)
    assert (user.email, user.is_validator, user.is_staff) == ("Person@example.org", True, False)
    event = AuditEvent.objects.get(action=actions.USER_CREATED)
    assert (event.actor, event.target_id) == (staff, str(user.pk))
    assert event.data == {
        "user": str(user.public_id),
        "flags": {
            "is_active": True,
            "is_staff": False,
            "is_validator": True,
            "is_superuser": False,
        },
    }
    assert TEST_PASSWORD not in str(event.data)
    assert user.password not in str(event.data)


@pytest.mark.django_db
def test_a_user_created_without_a_password_cannot_log_in() -> None:
    user = services.create_user(
        make_superuser(), email="p@example.org", name="", password=None, flags=UserFlags()
    )

    assert not user.has_usable_password()


@pytest.mark.django_db
def test_create_user_refuses_a_weak_password() -> None:
    with pytest.raises(WeakPasswordError, match="too short"):
        services.create_user(
            None, email="p@example.org", name="", password=TEST_PASSWORD[:5], flags=UserFlags()
        )

    assert not User.objects.filter(email="p@example.org").exists()


@pytest.mark.django_db
def test_create_user_refuses_an_email_in_use() -> None:
    make_user("p@example.org")

    with pytest.raises(EmailInUseError):
        services.create_user(
            None, email="p@example.org", name="", password=TEST_PASSWORD, flags=UserFlags()
        )


@pytest.mark.django_db
def test_create_user_refuses_an_email_in_use_in_another_letter_case() -> None:
    make_user("Owner@example.eu")

    with pytest.raises(EmailInUseError):
        services.create_user(
            None, email="owner@example.eu", name="", password=None, flags=UserFlags()
        )

    assert User.objects.with_email("OWNER@example.eu").count() == 1


@pytest.mark.django_db
def test_the_database_refuses_two_users_whose_emails_differ_only_in_case() -> None:
    make_user("Owner@example.eu")

    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("owner@EXAMPLE.eu", None)


@pytest.mark.django_db
def test_a_users_email_cannot_become_another_users_in_another_case() -> None:
    make_user("taken@example.org")
    user = make_user("mine@example.org")

    with pytest.raises(EmailInUseError):
        services.change_user_email(make_superuser(), user, "TAKEN@example.org")

    user.refresh_from_db()
    assert user.email == "mine@example.org"


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_create_a_user() -> None:
    with pytest.raises(SuperuserRequiredError):
        services.create_user(
            make_user(is_staff=True),
            email="p@example.org",
            name="",
            password=None,
            flags=UserFlags(),
        )

    assert not User.objects.filter(email="p@example.org").exists()


@pytest.mark.django_db
def test_changing_flags_records_one_event_with_each_change() -> None:
    staff, user = make_superuser(), make_user()

    services.set_user_flags(staff, user, UserFlags(is_active=False, is_validator=True))

    user.refresh_from_db()
    assert (user.is_active, user.is_validator) == (False, True)
    event = AuditEvent.objects.get(action=actions.USER_FLAGS_CHANGED)
    assert (event.actor, event.target_id) == (staff, str(user.pk))
    assert event.data == {
        "user": str(user.public_id),
        "changes": {
            "is_active": {"from": True, "to": False},
            "is_validator": {"from": False, "to": True},
        },
    }


@pytest.mark.django_db
def test_setting_the_flags_a_user_already_has_records_nothing() -> None:
    user = make_user(is_validator=True)

    services.set_user_flags(make_superuser(), user, UserFlags(is_validator=True))

    assert not AuditEvent.objects.filter(action=actions.USER_FLAGS_CHANGED).exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_deactivate_a_superuser() -> None:
    root = make_superuser()

    with pytest.raises(SuperuserRequiredError):
        services.set_user_flags(
            make_user(is_staff=True),
            root,
            UserFlags(is_active=False, is_staff=True, is_superuser=True),
        )

    root.refresh_from_db()
    assert root.is_active


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_make_themselves_superuser() -> None:
    staff = make_user(is_staff=True)

    with pytest.raises(SuperuserRequiredError):
        services.set_user_flags(staff, staff, UserFlags(is_staff=True, is_superuser=True))

    staff.refresh_from_db()
    assert not staff.is_superuser
    assert not AuditEvent.objects.filter(action=actions.USER_FLAGS_CHANGED).exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_grant_staff_status() -> None:
    user = make_user()

    with pytest.raises(SuperuserRequiredError):
        services.set_user_flags(make_user(is_staff=True), user, UserFlags(is_staff=True))

    user.refresh_from_db()
    assert not user.is_staff


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_remove_staff_status() -> None:
    other = make_user(is_staff=True)

    with pytest.raises(SuperuserRequiredError):
        services.set_user_flags(make_user(is_staff=True), other, UserFlags())

    other.refresh_from_db()
    assert other.is_staff


@pytest.mark.django_db
def test_an_inactive_superuser_cannot_grant_superuser_status() -> None:
    former = make_user(is_staff=True, is_superuser=True, is_active=False)
    user = make_user()

    with pytest.raises(SuperuserRequiredError):
        services.set_user_flags(former, user, UserFlags(is_superuser=True))


@pytest.mark.django_db
def test_a_superuser_grants_staff_and_superuser_status() -> None:
    user = make_user()

    services.set_user_flags(
        make_superuser(),
        user,
        UserFlags(is_staff=True, is_superuser=True),
    )

    user.refresh_from_db()
    assert (user.is_staff, user.is_superuser) == (True, True)


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_create_a_staff_user() -> None:
    with pytest.raises(SuperuserRequiredError):
        services.create_user(
            make_user(is_staff=True),
            email="p@example.org",
            name="",
            password=None,
            flags=UserFlags(is_staff=True),
        )

    assert not User.objects.filter(email="p@example.org").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("origin", [Origin.WEB, Origin.API, Origin.WORKER])
def test_no_actor_is_refused_as_superuser_unless_the_origin_is_the_command_line(
    origin: Origin,
) -> None:
    with declared_origin(origin), pytest.raises(SuperuserRequiredError):
        services.create_user(None, email="p@example.org", name="", password=None, flags=UserFlags())

    assert not User.objects.filter(email="p@example.org").exists()


@pytest.mark.django_db
def test_no_actor_at_the_command_line_is_the_operator_who_may_create_a_superuser() -> None:
    with declared_origin(Origin.CLI):
        user = services.create_user(
            None,
            email="p@example.org",
            name="",
            password=None,
            flags=UserFlags(is_staff=True, is_superuser=True),
        )

    assert (user.is_staff, user.is_superuser) == (True, True)
    event = AuditEvent.objects.get(action=actions.USER_CREATED)
    assert (event.actor, event.origin) == (None, Origin.CLI)


@pytest.mark.django_db
def test_the_email_migration_stops_on_existing_case_variant_addresses() -> None:
    migration = importlib.import_module(
        "kanon.accounts.migrations.0003_user_email_unique_ignoring_case"
    )
    constraint = next(
        constraint
        for constraint in User._meta.constraints
        if constraint.name == "accounts_user_email_unique_ignoring_case"
    )
    # The state before the migration, inside this test's transaction, which rolls it back.
    with connection.schema_editor() as editor:
        editor.remove_constraint(User, constraint)
    make_user("Owner@example.eu")
    make_user("owner@example.eu")

    with pytest.raises(migration.CaseVariantEmailsError, match="1 email address"):
        migration.refuse_case_variant_emails(django_apps, None)
