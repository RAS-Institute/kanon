import pytest
from django.contrib.auth.models import Group, Permission
from django.test import Client

from kanon.accounts.models import Membership, Organisation, User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import (
    TEST_PASSWORD,
    make_member,
    make_membership,
    make_organisation,
    make_superuser,
    make_user,
    staff_client,
)


@pytest.mark.django_db
def test_staff_create_a_user_in_the_admin(client: Client) -> None:
    response = staff_client(client).post(
        "/admin/accounts/user/add/",
        {
            "email": "new.person@example.org",
            "name": "New Person",
            "usable_password": "true",
            "password1": TEST_PASSWORD,
            "password2": TEST_PASSWORD,
        },
    )

    assert response.status_code == 302
    assert User.objects.get(email="new.person@example.org").check_password(TEST_PASSWORD)


@pytest.mark.django_db
def test_staff_create_a_user_with_no_usable_password_in_the_admin(client: Client) -> None:
    staff = staff_client(client)
    before = AuditEvent.objects.filter(action=actions.USER_CREATED).count()

    response = staff.post(
        "/admin/accounts/user/add/",
        {"email": "no.password@example.org", "name": "No Password", "usable_password": "false"},
    )

    assert response.status_code == 302
    user = User.objects.get(email="no.password@example.org")
    assert not user.has_usable_password()
    assert AuditEvent.objects.filter(action=actions.USER_CREATED).count() == before + 1


@pytest.mark.django_db
def test_admin_does_not_add_or_delete_organisations_or_edit_memberships(client: Client) -> None:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER)
    staff = staff_client(client)

    assert staff.get("/admin/accounts/organisation/add/").status_code == 403
    assert staff.get(f"/admin/accounts/organisation/{organisation.pk}/delete/").status_code == 403
    assert staff.get("/admin/accounts/membership/add/").status_code == 403
    assert staff.get("/admin/accounts/membership/").status_code == 200


@pytest.mark.django_db
def test_a_user_created_in_the_admin_leaves_one_event_naming_the_admin(client: Client) -> None:
    staff = staff_client(client)
    before = AuditEvent.objects.count()

    staff.post(
        "/admin/accounts/user/add/",
        {
            "email": "new.person@example.org",
            "name": "New Person",
            "usable_password": "true",
            "password1": TEST_PASSWORD,
            "password2": TEST_PASSWORD,
        },
    )

    user = User.objects.get(email="new.person@example.org")
    event = AuditEvent.objects.get(action=actions.USER_CREATED)
    assert AuditEvent.objects.count() == before + 1
    assert (event.actor, event.target_id) == (User.objects.get(is_staff=True), str(user.pk))
    assert TEST_PASSWORD not in str(event.data)
    assert user.password not in str(event.data)


def user_change_form(user: User, **changes: object) -> dict[str, object]:
    """The admin's change form for `user` as it would be posted, with `changes` applied."""
    fields: dict[str, object] = {
        "email": user.email,
        "name": user.name,
        "is_active": user.is_active,
        "is_staff": user.is_staff,
        "is_validator": user.is_validator,
        "is_superuser": user.is_superuser,
    } | changes
    return {name: "on" if value is True else value for name, value in fields.items() if value}


@pytest.mark.django_db
def test_making_a_user_a_validator_in_the_admin_leaves_one_event(client: Client) -> None:
    user = make_user()
    staff = staff_client(client)

    response = staff.post(
        f"/admin/accounts/user/{user.pk}/change/", user_change_form(user, is_validator=True)
    )

    assert response.status_code == 302
    event = AuditEvent.objects.get(action=actions.USER_FLAGS_CHANGED)
    assert event.data == {
        "user": str(user.public_id),
        "changes": {"is_validator": {"from": False, "to": True}},
    }


@pytest.mark.django_db
def test_deactivating_a_user_in_the_admin_leaves_one_event(client: Client) -> None:
    user = make_user()
    staff = staff_client(client)

    staff.post(f"/admin/accounts/user/{user.pk}/change/", user_change_form(user, is_active=False))

    user.refresh_from_db()
    assert not user.is_active
    event = AuditEvent.objects.get(action=actions.USER_FLAGS_CHANGED)
    assert event.data["changes"] == {"is_active": {"from": True, "to": False}}


@pytest.mark.django_db
def test_changing_a_users_email_in_the_admin_leaves_one_event_without_the_address(
    client: Client,
) -> None:
    user = make_user("old.address@example.org")
    staff = staff_client(client)

    response = staff.post(
        f"/admin/accounts/user/{user.pk}/change/",
        user_change_form(user, email="new.address@example.org"),
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.email == "new.address@example.org"
    event = AuditEvent.objects.get(action=actions.USER_EMAIL_CHANGED)
    assert (event.actor, event.target_id) == (User.objects.get(is_staff=True), str(user.pk))
    assert event.data == {"user": str(user.public_id)}


@pytest.mark.django_db
def test_granting_a_permission_in_the_admin_leaves_one_event_naming_it(client: Client) -> None:
    user = make_user()
    change_user = Permission.objects.get(codename="change_user")
    staff = staff_client(client)

    response = staff.post(
        f"/admin/accounts/user/{user.pk}/change/",
        user_change_form(user, user_permissions=[change_user.pk]),
    )

    assert response.status_code == 302
    assert user.has_perm("accounts.change_user")
    event = AuditEvent.objects.get(action=actions.USER_PERMISSIONS_CHANGED)
    assert event.actor == User.objects.get(is_staff=True)
    assert event.data == {
        "user": str(user.public_id),
        "added": ["accounts.change_user"],
        "removed": [],
    }


@pytest.mark.django_db
def test_removing_a_user_from_a_group_in_the_admin_leaves_one_event_naming_it(
    client: Client,
) -> None:
    user = make_user()
    reviewers, auditors = Group.objects.create(name="Reviewers"), Group.objects.create(name="Audit")
    user.groups.set([reviewers, auditors])
    staff = staff_client(client)

    response = staff.post(
        f"/admin/accounts/user/{user.pk}/change/", user_change_form(user, groups=[auditors.pk])
    )

    assert response.status_code == 302
    assert list(user.groups.all()) == [auditors]
    event = AuditEvent.objects.get(action=actions.USER_GROUPS_CHANGED)
    assert event.data == {"user": str(user.public_id), "added": [], "removed": ["Reviewers"]}


@pytest.mark.django_db
def test_saving_a_user_unchanged_in_the_admin_leaves_no_event(client: Client) -> None:
    user = make_user()
    staff = staff_client(client)

    staff.post(f"/admin/accounts/user/{user.pk}/change/", user_change_form(user))

    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_setting_a_password_in_the_admin_leaves_one_event_without_the_password(
    client: Client,
) -> None:
    user = make_user()
    staff = staff_client(client)

    response = staff.post(
        f"/admin/accounts/user/{user.pk}/password/",
        {"password1": TEST_PASSWORD, "password2": TEST_PASSWORD},
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)
    event = AuditEvent.objects.get(action=actions.USER_PASSWORD_CHANGED)
    assert (event.actor, event.target_id) == (User.objects.get(is_staff=True), str(user.pk))
    assert event.data == {"user": str(user.public_id), "usable": True}
    assert TEST_PASSWORD not in str(event.data)
    assert user.password not in str(event.data)


@pytest.mark.django_db
def test_disabling_password_login_in_the_admin_leaves_one_event(client: Client) -> None:
    user = make_user(password=TEST_PASSWORD)
    staff = staff_client(client)

    staff.post(
        f"/admin/accounts/user/{user.pk}/password/",
        {"usable_password": "false", "unset-password": "1"},
    )

    user.refresh_from_db()
    assert not user.has_usable_password()
    event = AuditEvent.objects.get(action=actions.USER_PASSWORD_CHANGED)
    assert event.data == {"user": str(user.public_id), "usable": False}


@pytest.mark.django_db
def test_the_admin_refuses_to_delete_the_sole_active_owner_of_an_organisation(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    staff = staff_client(client)

    response = staff.post(f"/admin/accounts/user/{owner.pk}/delete/", {"post": "yes"})

    assert response.status_code == 200
    assert "Cannot delete" in response.content.decode()
    assert Membership.objects.filter(organisation=organisation, role=Role.OWNER).exists()
    assert User.objects.filter(pk=owner.pk).exists()
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_the_admin_bulk_delete_refuses_the_sole_active_owner_of_an_organisation(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    other = make_user()
    staff = staff_client(client)

    response = staff.post(
        "/admin/accounts/user/",
        {"action": "delete_selected", "_selected_action": [owner.pk, other.pk], "post": "yes"},
    )

    assert response.status_code == 200
    assert User.objects.filter(pk__in=[owner.pk, other.pk]).count() == 2
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_deleting_a_user_in_the_admin_leaves_one_event_per_membership_and_one_for_the_user(
    client: Client,
) -> None:
    first, second = make_organisation(), make_organisation()
    make_member(first, Role.OWNER)
    user = make_member(first, Role.OWNER)
    make_membership(user, second, Role.REVIEWER)
    staff = staff_client(client)

    response = staff.post(f"/admin/accounts/user/{user.pk}/delete/", {"post": "yes"})

    assert response.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()
    removed = AuditEvent.objects.filter(action=actions.MEMBER_REMOVED).order_by("pk")
    assert [(event.organisation, event.data["role"]) for event in removed] == [
        (first, "owner"),
        (second, "reviewer"),
    ]
    assert AuditEvent.objects.get(action=actions.USER_DELETED).data == {"user": str(user.public_id)}


@pytest.mark.django_db
def test_the_admin_bulk_delete_leaves_one_event_per_membership(client: Client) -> None:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER)
    first, second = make_member(organisation, Role.VIEWER), make_member(organisation, Role.VIEWER)
    staff = staff_client(client)

    response = staff.post(
        "/admin/accounts/user/",
        {"action": "delete_selected", "_selected_action": [first.pk, second.pk], "post": "yes"},
    )

    assert response.status_code == 302
    assert not User.objects.filter(pk__in=[first.pk, second.pk]).exists()
    assert AuditEvent.objects.filter(action=actions.MEMBER_REMOVED).count() == 2
    assert AuditEvent.objects.filter(action=actions.USER_DELETED).count() == 2


def staff_who_may_manage_users(client: Client) -> User:
    """Staff, not superuser, holding every Django permission on users."""
    staff = make_user(is_staff=True)
    staff.user_permissions.set(
        Permission.objects.filter(content_type__app_label="accounts", codename__endswith="_user")
    )
    client.force_login(staff)
    return staff


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_make_themselves_superuser_in_the_admin(
    client: Client,
) -> None:
    staff = staff_who_may_manage_users(client)
    held = list(staff.user_permissions.values_list("pk", flat=True))

    response = client.post(
        f"/admin/accounts/user/{staff.pk}/change/",
        user_change_form(staff, is_superuser=True, user_permissions=held),
    )

    assert response.status_code == 403
    staff.refresh_from_db()
    assert not staff.is_superuser
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_grant_themselves_permissions_in_the_admin(
    client: Client,
) -> None:
    staff = staff_who_may_manage_users(client)
    held = set(staff.user_permissions.values_list("pk", flat=True))

    response = client.post(
        f"/admin/accounts/user/{staff.pk}/change/",
        user_change_form(
            staff, user_permissions=list(Permission.objects.values_list("pk", flat=True))
        ),
    )

    assert response.status_code == 403
    assert set(staff.user_permissions.values_list("pk", flat=True)) == held
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_set_a_superusers_password_in_the_admin(
    client: Client,
) -> None:
    root = make_user(password=TEST_PASSWORD, is_staff=True, is_superuser=True)
    staff_who_may_manage_users(client)
    new_password = TEST_PASSWORD[::-1]

    response = client.post(
        f"/admin/accounts/user/{root.pk}/password/",
        {"set_usable_password": "true", "password1": new_password, "password2": new_password},
    )

    assert response.status_code == 403
    root.refresh_from_db()
    assert root.check_password(TEST_PASSWORD)
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_add_or_delete_users_in_the_admin(
    client: Client,
) -> None:
    root = make_superuser()
    staff_who_may_manage_users(client)

    added = client.post(
        "/admin/accounts/user/add/",
        {"email": "p@example.org", "name": "", "usable_password": "false"},
    )
    deleted = client.post(f"/admin/accounts/user/{root.pk}/delete/", {"post": "yes"})

    assert (added.status_code, deleted.status_code) == (403, 403)
    assert not User.objects.filter(email="p@example.org").exists()
    assert User.objects.filter(pk=root.pk).exists()


@pytest.mark.django_db
def test_staff_who_are_not_superusers_see_users_read_only_in_the_admin(client: Client) -> None:
    user = make_user()
    staff_who_may_manage_users(client)

    response = client.get(f"/admin/accounts/user/{user.pk}/change/")

    assert response.status_code == 200
    assert 'name="email"' not in response.content.decode()


@pytest.mark.django_db
def test_the_admin_bulk_delete_refuses_all_the_active_owners_of_an_organisation_together(
    client: Client,
) -> None:
    organisation = make_organisation()
    first, second = make_member(organisation, Role.OWNER), make_member(organisation, Role.OWNER)
    staff = staff_client(client)

    response = staff.post(
        "/admin/accounts/user/",
        {"action": "delete_selected", "_selected_action": [first.pk, second.pk], "post": "yes"},
    )

    assert response.status_code == 200
    assert "would have no active owner left" in response.content.decode()
    assert User.objects.filter(pk__in=[first.pk, second.pk]).count() == 2
    assert Membership.objects.filter(organisation=organisation, role=Role.OWNER).count() == 2
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_a_superuser_grants_superuser_status_in_the_admin(client: Client) -> None:
    user = make_user(is_staff=True)

    staff_client(client).post(
        f"/admin/accounts/user/{user.pk}/change/", user_change_form(user, is_superuser=True)
    )

    user.refresh_from_db()
    assert user.is_superuser


@pytest.mark.django_db
def test_flagging_an_organisation_for_evaluation_in_the_admin_leaves_one_event(
    client: Client,
) -> None:
    organisation = make_organisation()

    response = staff_client(client).post(
        f"/admin/accounts/organisation/{organisation.pk}/change/",
        {"name": organisation.name, "slug": organisation.slug, "is_evaluation": "on"},
    )

    assert response.status_code == 302
    organisation.refresh_from_db()
    assert organisation.is_evaluation
    event = AuditEvent.objects.get(action=actions.ORGANISATION_EVALUATION_CHANGED)
    assert (event.actor, event.organisation, event.origin) == (
        User.objects.get(is_superuser=True),
        organisation,
        Origin.WEB,
    )
    assert event.data == {"is_evaluation": True}


@pytest.mark.django_db
def test_renaming_an_organisation_in_the_admin_leaves_no_evaluation_event(
    client: Client,
) -> None:
    organisation = make_organisation()

    staff_client(client).post(
        f"/admin/accounts/organisation/{organisation.pk}/change/",
        {"name": "Renamed", "slug": organisation.slug},
    )

    assert Organisation.objects.get(pk=organisation.pk).name == "Renamed"
    assert not AuditEvent.objects.filter(action=actions.ORGANISATION_EVALUATION_CHANGED).exists()
