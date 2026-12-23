"""Organisation switching and the member pages, through HTTP."""

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from kanon.accounts.middleware import SESSION_KEY
from kanon.accounts.models import Membership, Organisation
from kanon.accounts.permissions import Role
from tests.factories import (
    logged_in_member,
    make_member,
    make_membership,
    make_organisation,
    make_user,
)

MEMBERS = reverse("accounts:members")


def switch(client: Client, organisation: Organisation) -> int:
    url = reverse("accounts:switch-organisation", args=[organisation.public_id])
    return client.post(url).status_code


@pytest.mark.django_db
def test_user_in_two_organisations_sees_only_the_current_ones_members(client: Client) -> None:
    first, second = make_organisation("First"), make_organisation("Second")
    user = make_user()
    make_membership(user, first, Role.OWNER)
    make_membership(user, second, Role.VIEWER)
    make_member(first, Role.VIEWER, email="only.in.first@example.org")
    make_member(second, Role.VIEWER, email="only.in.second@example.org")
    client.force_login(user)

    switch(client, first)
    first_page = client.get(MEMBERS).content.decode()
    switch(client, second)
    second_page = client.get(MEMBERS).content.decode()

    assert "only.in.first@example.org" in first_page
    assert "only.in.second@example.org" not in first_page
    assert "only.in.second@example.org" in second_page
    assert "only.in.first@example.org" not in second_page


@pytest.mark.django_db
def test_switching_to_an_organisation_the_user_is_not_a_member_of_is_404(client: Client) -> None:
    logged_in_member(client, make_organisation(), Role.OWNER)

    assert switch(client, make_organisation()) == 404


@pytest.mark.django_db
def test_member_of_one_organisation_gets_404_on_anothers_member(client: Client) -> None:
    logged_in_member(client, make_organisation(), Role.OWNER)
    other_membership = make_membership(make_user(), make_organisation(), Role.VIEWER)

    role_response = client.post(
        reverse("accounts:change-role", args=[other_membership.public_id]), {"role": "owner"}
    )
    remove_response = client.post(
        reverse("accounts:remove-member", args=[other_membership.public_id])
    )

    assert (role_response.status_code, remove_response.status_code) == (404, 404)
    other_membership.refresh_from_db()
    assert other_membership.role == Role.VIEWER


@pytest.mark.django_db
def test_a_session_naming_another_organisation_is_not_trusted(client: Client) -> None:
    logged_in_member(client, make_organisation(), Role.OWNER)
    other = make_organisation()
    make_member(other, Role.VIEWER, email="only.in.other@example.org")
    session = client.session
    session[SESSION_KEY] = other.pk
    session.save()

    response = client.get(MEMBERS)

    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:organisations")
    assert SESSION_KEY not in client.session


@pytest.mark.django_db
def test_a_removed_member_loses_the_organisation_at_the_next_request(client: Client) -> None:
    organisation = make_organisation()
    user = logged_in_member(client, organisation, Role.VIEWER)
    Membership.objects.filter(user=user).delete()

    assert client.get(MEMBERS)["Location"] == reverse("accounts:organisations")


@pytest.mark.django_db
def test_member_pages_without_a_current_organisation_redirect_to_the_picker(
    client: Client,
) -> None:
    client.force_login(make_user())

    response = client.get(MEMBERS)

    assert response["Location"] == reverse("accounts:organisations")


def test_member_pages_send_an_anonymous_visitor_to_login(client: Client) -> None:
    response = client.get(MEMBERS)

    assert response["Location"].startswith(reverse("accounts:login"))


@pytest.mark.django_db
def test_picker_lists_only_the_users_organisations(client: Client) -> None:
    user = make_user()
    make_membership(user, make_organisation("Mine"), Role.VIEWER)
    make_organisation("Somebody else's")
    client.force_login(user)

    page = client.get(reverse("accounts:organisations")).content.decode()

    assert "Mine" in page
    assert "Somebody else" not in page


@pytest.mark.django_db
def test_owner_adds_a_member_through_the_form(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.OWNER)
    user = make_user("colleague@example.org")

    response = client.post(
        reverse("accounts:add-member"), {"email": "colleague@example.org", "role": "reviewer"}
    )

    assert response["Location"] == MEMBERS
    assert Membership.objects.get(user=user, organisation=organisation).role == Role.REVIEWER


@pytest.mark.django_db
def test_an_invalid_form_is_reported_and_changes_nothing(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.OWNER)

    response = client.post(
        reverse("accounts:add-member"), {"email": "not an email", "role": "reviewer"}, follow=True
    )

    assert "The form was not accepted" in response.content.decode()
    assert Membership.objects.filter(organisation=organisation).count() == 1


@pytest.mark.django_db
def test_viewer_cannot_post_member_changes(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.VIEWER)
    make_user("colleague@example.org")

    response = client.post(
        reverse("accounts:add-member"), {"email": "colleague@example.org", "role": "owner"}
    )

    assert response.status_code == 403
    assert Membership.objects.filter(organisation=organisation).count() == 1


@pytest.mark.django_db
def test_viewer_sees_the_member_list_without_the_forms(client: Client) -> None:
    logged_in_member(client, make_organisation(), Role.VIEWER)

    page = client.get(MEMBERS).content.decode()

    assert reverse("accounts:add-member") not in page


@pytest.mark.django_db
def test_removing_the_last_owner_through_the_page_is_refused_with_a_message(
    client: Client,
) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    ownership = Membership.objects.get(user=owner)

    response = client.post(
        reverse("accounts:remove-member", args=[ownership.public_id]), follow=True
    )

    assert "at least one owner" in response.content.decode()
    assert Membership.objects.filter(pk=ownership.pk).exists()


@pytest.mark.django_db
def test_owner_changes_a_role_through_the_page(client: Client) -> None:
    organisation = make_organisation()
    logged_in_member(client, organisation, Role.OWNER)
    target = make_membership(make_user(), organisation, Role.VIEWER)

    response = client.post(
        reverse("accounts:change-role", args=[target.public_id]), {"role": "reviewer"}, follow=True
    )

    target.refresh_from_db()
    assert target.role == Role.REVIEWER
    assert "The role was changed." in response.content.decode()


@pytest.mark.django_db
def test_staff_create_an_organisation_and_it_becomes_current(client: Client) -> None:
    client.force_login(make_user(is_staff=True))

    response = client.post(
        reverse("accounts:create-organisation"), {"name": "New", "slug": "new"}, follow=True
    )

    assert "Members of New" in response.content.decode()


@pytest.mark.django_db
def test_a_user_who_is_not_staff_cannot_create_an_organisation(client: Client) -> None:
    client.force_login(make_user())

    response = client.post(reverse("accounts:create-organisation"), {"name": "New", "slug": "new"})

    assert response.status_code == 403
    assert not Organisation.objects.exists()


@pytest.mark.django_db
def test_members_page_reads_the_users_own_membership_at_most_twice(client: Client) -> None:
    organisation = make_organisation()
    owner = logged_in_member(client, organisation, Role.OWNER)
    own_membership = f'"accounts_membership"."user_id" = {owner.pk}'

    with CaptureQueriesContext(connection) as queries:
        response = client.get(MEMBERS)

    assert response.status_code == 200
    assert sum(own_membership in query["sql"] for query in queries.captured_queries) <= 2
