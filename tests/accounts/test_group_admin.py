"""Django's Group admin, limited to active superusers and audited: a group grants its permissions to
every member, so changing one is a way to superuser, as changing a user is."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.test import Client

from kanon.accounts import services
from kanon.accounts.errors import SuperuserRequiredError
from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import make_superuser, make_user

GROUP_ACTIONS = (actions.GROUP_CREATED, actions.GROUP_CHANGED, actions.GROUP_DELETED)


def every_permission_id() -> list[int]:
    return list(Permission.objects.values_list("pk", flat=True))


def staff_with_every_group_permission(group: Group) -> User:
    """Staff, not superuser, who belong to `group` and hold every Django permission on groups:
    the user who could grant themselves everything through Django's own Group admin."""
    staff = make_user(is_staff=True)
    staff.user_permissions.set(Permission.objects.filter(content_type__model="group"))
    staff.groups.add(group)
    return staff


def group_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action__in=GROUP_ACTIONS).order_by("pk"))


@pytest.mark.django_db
def test_staff_who_are_not_superusers_get_403_on_every_group_admin_page(client: Client) -> None:
    group = Group.objects.create(name="Editors")
    client.force_login(staff_with_every_group_permission(group))

    statuses = [
        client.get(path).status_code
        for path in (
            "/admin/auth/group/",
            "/admin/auth/group/add/",
            f"/admin/auth/group/{group.pk}/change/",
            f"/admin/auth/group/{group.pk}/delete/",
            f"/admin/auth/group/{group.pk}/history/",
        )
    ]

    assert statuses == [403, 403, 403, 403, 403]


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_grant_their_group_every_permission(
    client: Client,
) -> None:
    group = Group.objects.create(name="Editors")
    staff = staff_with_every_group_permission(group)
    client.force_login(staff)

    response = client.post(
        f"/admin/auth/group/{group.pk}/change/",
        {"name": "Editors", "permissions": every_permission_id()},
    )

    assert response.status_code == 403
    assert not group.permissions.exists()
    assert group_events() == []


@pytest.mark.django_db
def test_staff_who_are_not_superusers_cannot_add_or_delete_groups(client: Client) -> None:
    group = Group.objects.create(name="Editors")
    client.force_login(staff_with_every_group_permission(group))

    added = client.post("/admin/auth/group/add/", {"name": "Everything"})
    deleted = client.post(f"/admin/auth/group/{group.pk}/delete/", {"post": "yes"})
    bulk = client.post(
        "/admin/auth/group/",
        {"action": "delete_selected", "_selected_action": [group.pk], "post": "yes"},
    )

    assert (added.status_code, deleted.status_code, bulk.status_code) == (403, 403, 403)
    assert list(Group.objects.values_list("name", flat=True)) == ["Editors"]


@pytest.mark.django_db
def test_a_superuser_adding_a_group_leaves_one_event_naming_it_and_its_permissions(
    client: Client,
) -> None:
    root = make_superuser()
    client.force_login(root)
    permission = Permission.objects.get(codename="view_user")

    response = client.post(
        "/admin/auth/group/add/", {"name": "Readers", "permissions": [permission.pk]}
    )

    assert response.status_code == 302
    group = Group.objects.get(name="Readers")
    assert list(group.permissions.all()) == [permission]
    [event] = group_events()
    assert (event.action, event.actor, event.target_id) == (
        actions.GROUP_CREATED,
        root,
        str(group.pk),
    )
    assert event.data == {"group": "Readers", "added": ["accounts.view_user"], "removed": []}


@pytest.mark.django_db
def test_a_superuser_changing_a_group_leaves_one_event_with_what_changed(client: Client) -> None:
    root = make_superuser()
    client.force_login(root)
    kept = Permission.objects.get(codename="view_user")
    dropped = Permission.objects.get(codename="view_group")
    group = Group.objects.create(name="Readers")
    group.permissions.set([kept, dropped])
    added = Permission.objects.get(codename="change_user")

    response = client.post(
        f"/admin/auth/group/{group.pk}/change/",
        {"name": "Writers", "permissions": [kept.pk, added.pk]},
    )

    assert response.status_code == 302
    assert set(group.permissions.all()) == {kept, added}
    [event] = group_events()
    assert (event.action, event.actor) == (actions.GROUP_CHANGED, root)
    assert event.data == {
        "group": "Writers",
        "renamed_from": "Readers",
        "added": ["accounts.change_user"],
        "removed": ["auth.view_group"],
    }


@pytest.mark.django_db
def test_a_superuser_saving_a_group_unchanged_leaves_no_event(client: Client) -> None:
    client.force_login(make_superuser())
    group = Group.objects.create(name="Readers")

    client.post(f"/admin/auth/group/{group.pk}/change/", {"name": "Readers"})

    assert group_events() == []


@pytest.mark.django_db
def test_a_superuser_deleting_a_group_leaves_one_event(client: Client) -> None:
    root = make_superuser()
    client.force_login(root)
    group = Group.objects.create(name="Readers")
    group.permissions.set([Permission.objects.get(codename="view_user")])

    response = client.post(f"/admin/auth/group/{group.pk}/delete/", {"post": "yes"})

    assert response.status_code == 302
    assert not Group.objects.exists()
    [event] = group_events()
    assert (event.action, event.actor) == (actions.GROUP_DELETED, root)
    assert event.data == {"group": "Readers", "removed": ["accounts.view_user"]}


@pytest.mark.django_db
def test_the_group_admin_bulk_delete_leaves_one_event_per_group(client: Client) -> None:
    client.force_login(make_superuser())
    groups = [Group.objects.create(name=name) for name in ("Readers", "Writers")]

    client.post(
        "/admin/auth/group/",
        {
            "action": "delete_selected",
            "_selected_action": [group.pk for group in groups],
            "post": "yes",
        },
    )

    assert not Group.objects.exists()
    assert [event.data["group"] for event in group_events()] == ["Readers", "Writers"]


@pytest.mark.django_db
def test_the_group_services_refuse_staff_who_are_not_superusers() -> None:
    group = Group.objects.create(name="Editors")
    staff = staff_with_every_group_permission(group)

    with pytest.raises(SuperuserRequiredError):
        services.save_group(staff, group, Permission.objects.all())
    with pytest.raises(SuperuserRequiredError):
        services.delete_group(staff, group)

    assert not group.permissions.exists()
    assert Group.objects.filter(pk=group.pk).exists()
