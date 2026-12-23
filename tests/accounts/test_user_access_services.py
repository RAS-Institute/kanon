"""Changing a user's email, password, groups and permissions, and deleting a user: superusers
only, each change audited, and no organisation left without an active owner."""

import pytest
from django.contrib.auth.models import Group, Permission

from kanon.accounts import services
from kanon.accounts.errors import (
    EmailInUseError,
    LastOwnerError,
    SuperuserRequiredError,
    WeakPasswordError,
)
from kanon.accounts.models import Membership, User
from kanon.accounts.permissions import Role
from kanon.accounts.selectors import organisations_only_owned_by
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import (
    TEST_PASSWORD,
    make_member,
    make_membership,
    make_organisation,
    make_superuser,
    make_user,
)


@pytest.mark.django_db
def test_changing_an_email_to_one_in_use_is_refused_without_an_event() -> None:
    make_user("taken@example.org")
    user = make_user("mine@example.org")

    with pytest.raises(EmailInUseError):
        services.change_user_email(make_superuser(), user, "taken@example.org")

    user.refresh_from_db()
    assert user.email == "mine@example.org"
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_change_a_superusers_email() -> None:
    root = make_user("root@example.org", is_staff=True, is_superuser=True)

    with pytest.raises(SuperuserRequiredError):
        services.change_user_email(make_user(is_staff=True), root, "other@example.org")

    root.refresh_from_db()
    assert root.email == "root@example.org"


@pytest.mark.django_db
def test_setting_a_weak_password_is_refused_without_an_event() -> None:
    user = make_user(password=TEST_PASSWORD)

    with pytest.raises(WeakPasswordError):
        services.set_user_password(make_superuser(), user, TEST_PASSWORD[:5])

    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_set_a_superusers_password() -> None:
    root = make_user(password=TEST_PASSWORD, is_staff=True, is_superuser=True)

    with pytest.raises(SuperuserRequiredError):
        services.set_user_password(make_user(is_staff=True), root, "an entirely new passphrase")

    root.refresh_from_db()
    assert root.check_password(TEST_PASSWORD)
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_grant_themselves_groups_or_permissions() -> None:
    staff = make_user(is_staff=True)

    with pytest.raises(SuperuserRequiredError):
        services.set_user_groups(staff, staff, [Group.objects.create(name="Reviewers")])
    with pytest.raises(SuperuserRequiredError):
        services.set_user_permissions(staff, staff, Permission.objects.all())

    assert not staff.groups.exists()
    assert not staff.user_permissions.exists()


@pytest.mark.django_db
def test_setting_the_permissions_a_user_already_has_records_nothing() -> None:
    user = make_user()
    permissions = list(Permission.objects.filter(codename__in=["view_user", "change_user"]))
    user.user_permissions.set(permissions)

    services.set_user_permissions(make_superuser(), user, permissions)

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_delete_user_refuses_the_last_active_owner_and_keeps_every_membership() -> None:
    owned, shared = make_organisation(), make_organisation()
    user = make_member(shared, Role.OWNER)
    make_member(shared, Role.OWNER)
    make_membership(user, owned, Role.OWNER)

    with pytest.raises(LastOwnerError):
        services.delete_user(make_superuser(), user)

    assert Membership.objects.filter(user=user).count() == 2
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_an_owner_beside_only_deactivated_owners_is_the_last_active_owner() -> None:
    organisation = make_organisation()
    user = make_member(organisation, Role.OWNER)
    make_membership(make_user(is_active=False), organisation, Role.OWNER)

    assert list(organisations_only_owned_by([user])) == [organisation]
    with pytest.raises(LastOwnerError):
        services.delete_user(make_superuser(), user)


@pytest.mark.django_db
def test_deleting_a_user_without_memberships_records_one_event() -> None:
    user = make_user()
    staff = make_superuser()

    services.delete_user(staff, user)

    assert not User.objects.filter(pk=user.pk).exists()
    event = AuditEvent.objects.get()
    assert (event.actor, event.action, event.organisation) == (staff, actions.USER_DELETED, None)


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_delete_a_superuser() -> None:
    root = make_superuser()

    with pytest.raises(SuperuserRequiredError):
        services.delete_user(make_user(is_staff=True), root)

    assert User.objects.filter(pk=root.pk).exists()
