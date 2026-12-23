"""Every state-changing account service leaves exactly one audit event, in its transaction."""

import pytest

from kanon.accounts import services
from kanon.accounts.errors import CapabilityRequiredError, LastOwnerError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import (
    make_api_token,
    make_member,
    make_membership,
    make_organisation,
    make_user,
)


def only_new_event(before: int) -> AuditEvent:
    events = list(AuditEvent.objects.filter(pk__gt=before))
    assert len(events) == 1
    return events[0]


def last_event_id() -> int:
    last = AuditEvent.objects.order_by("-pk").first()
    return 0 if last is None else last.pk


def owner_and_organisation() -> tuple[User, Organisation]:
    organisation = make_organisation()
    return make_member(organisation, Role.OWNER), organisation


@pytest.mark.django_db
def test_create_organisation_records_one_event() -> None:
    staff = make_user(is_staff=True)
    before = last_event_id()

    organisation = services.create_organisation(staff, name="New", slug="new-organisation")

    event = only_new_event(before)
    assert (event.action, event.actor, event.organisation) == (
        actions.ORGANISATION_CREATED,
        staff,
        organisation,
    )
    assert (event.target_type, event.target_id) == ("accounts.organisation", str(organisation.pk))


@pytest.mark.django_db
def test_add_member_records_one_event() -> None:
    owner, organisation = owner_and_organisation()
    user = make_user()
    before = last_event_id()

    membership = services.add_member(owner, organisation, email=user.email, role=Role.REVIEWER)

    event = only_new_event(before)
    assert (event.action, event.actor, event.organisation) == (
        actions.MEMBER_ADDED,
        owner,
        organisation,
    )
    assert event.target_id == str(membership.pk)
    assert event.data == {"user": str(user.public_id), "role": "reviewer"}


@pytest.mark.django_db
def test_change_role_records_one_event_with_the_previous_role() -> None:
    owner, organisation = owner_and_organisation()
    membership = make_membership(make_user(), organisation, Role.VIEWER)
    before = last_event_id()

    services.change_role(owner, membership, Role.REVIEWER)

    event = only_new_event(before)
    assert (event.action, event.target_id) == (actions.MEMBER_ROLE_CHANGED, str(membership.pk))
    assert event.data == {
        "user": str(membership.user.public_id),
        "role": "reviewer",
        "previous_role": "viewer",
    }


@pytest.mark.django_db
def test_remove_member_records_one_event_naming_the_removed_membership() -> None:
    owner, organisation = owner_and_organisation()
    membership = make_membership(make_user(), organisation, Role.VIEWER)
    membership_pk = membership.pk
    before = last_event_id()

    services.remove_member(owner, membership)

    event = only_new_event(before)
    assert (event.action, event.target_id, event.organisation) == (
        actions.MEMBER_REMOVED,
        str(membership_pk),
        organisation,
    )
    assert event.data == {"user": str(membership.user.public_id), "role": "viewer"}


@pytest.mark.django_db
def test_create_token_records_one_event_without_the_token() -> None:
    owner, organisation = owner_and_organisation()
    before = last_event_id()

    issued = make_api_token(owner, [Scope.REPORTS_READ], organisation)

    event = only_new_event(before)
    assert (event.action, event.target_id, event.organisation) == (
        actions.API_TOKEN_CREATED,
        str(issued.token.pk),
        organisation,
    )
    assert event.data == {"scopes": ["reports:read"]}


@pytest.mark.django_db
def test_revoke_token_records_one_event_and_a_second_revocation_none() -> None:
    user = make_user()
    issued = make_api_token(user, [Scope.CATALOGUE_READ])
    before = last_event_id()

    services.revoke_token(user, issued.token)
    services.revoke_token(user, issued.token)

    event = only_new_event(before)
    assert (event.action, event.actor, event.target_id) == (
        actions.API_TOKEN_REVOKED,
        user,
        str(issued.token.pk),
    )


@pytest.mark.django_db
def test_a_refused_change_records_no_event() -> None:
    owner, organisation = owner_and_organisation()
    viewer = make_member(organisation, Role.VIEWER)
    before = last_event_id()

    with pytest.raises(LastOwnerError):
        services.remove_member(owner, organisation.memberships.get(user=owner))
    with pytest.raises(CapabilityRequiredError):
        services.change_role(viewer, organisation.memberships.get(user=viewer), Role.OWNER)

    assert last_event_id() == before
