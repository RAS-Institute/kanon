"""The account services, called directly: each checks the actor's capability itself."""

import contextlib
import threading
from collections.abc import Callable

import pytest

from kanon.accounts import services
from kanon.accounts.errors import (
    AccountsError,
    AlreadyMemberError,
    CapabilityRequiredError,
    LastOwnerError,
    StaffRequiredError,
    UnknownOrganisationError,
    UnknownUserError,
)
from kanon.accounts.models import Membership, Organisation, User
from kanon.accounts.permissions import Capability, Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.concurrency import run_concurrently
from tests.factories import make_member, make_membership, make_organisation, make_user

MemberChange = Callable[[User, Organisation, Membership], object]

MEMBER_CHANGES: dict[str, MemberChange] = {
    "add_member": lambda actor, organisation, _target: services.add_member(
        actor, organisation, email=make_user().email, role=Role.VIEWER
    ),
    "change_role": lambda actor, _organisation, target: services.change_role(
        actor, target, Role.OWNER
    ),
    "remove_member": lambda actor, _organisation, target: services.remove_member(actor, target),
}


@pytest.mark.django_db
@pytest.mark.parametrize("change", MEMBER_CHANGES.values(), ids=MEMBER_CHANGES.keys())
@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER, None], ids=str)
def test_member_services_refuse_an_actor_without_manage_members(
    change: MemberChange, role: Role | None
) -> None:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER)
    target = make_membership(make_user(), organisation, Role.VIEWER)
    actor = make_user()
    if role is not None:
        make_membership(actor, organisation, role)
    memberships_before = set(Membership.objects.values_list("pk", "role"))

    with pytest.raises(CapabilityRequiredError):
        change(actor, organisation, target)

    assert set(Membership.objects.values_list("pk", "role")) == memberships_before


@pytest.mark.django_db
def test_an_owner_of_another_organisation_cannot_change_this_ones_members() -> None:
    organisation, other = make_organisation(), make_organisation()
    target = make_membership(make_user(), organisation, Role.VIEWER)
    outside_owner = make_member(other, Role.OWNER)

    with pytest.raises(CapabilityRequiredError):
        services.remove_member(outside_owner, target)

    assert Membership.objects.filter(pk=target.pk).exists()


@pytest.mark.django_db
def test_a_deactivated_owner_called_directly_cannot_add_a_member() -> None:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER)
    deactivated = make_member(organisation, Role.OWNER)
    User.objects.filter(pk=deactivated.pk).update(is_active=False, is_staff=True)
    deactivated.refresh_from_db()
    newcomer = make_user()

    with pytest.raises(CapabilityRequiredError) as refusal:
        services.add_member(deactivated, organisation, email=newcomer.email, role=Role.VIEWER)

    assert refusal.value.capability == Capability.MANAGE_MEMBERS
    assert not Membership.objects.filter(user=newcomer).exists()


@pytest.mark.django_db
def test_owner_adds_an_existing_user_by_email() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    user = make_user("new.member@example.org")

    membership = services.add_member(
        owner, organisation, email=" new.member@EXAMPLE.org ", role=Role.REVIEWER
    )

    assert (membership.user, membership.organisation, membership.role) == (
        user,
        organisation,
        Role.REVIEWER,
    )


@pytest.mark.django_db
def test_owner_adds_a_user_whose_address_is_typed_in_another_case() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    user = make_user("New.Member@example.org")

    membership = services.add_member(
        owner, organisation, email="new.member@example.org", role=Role.VIEWER
    )

    assert membership.user == user


@pytest.mark.django_db
def test_adding_an_unknown_email_is_refused() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    with pytest.raises(UnknownUserError):
        services.add_member(owner, organisation, email="nobody@example.org", role=Role.VIEWER)


@pytest.mark.django_db
def test_adding_an_inactive_user_is_refused() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    user = make_user(is_active=False)

    with pytest.raises(UnknownUserError):
        services.add_member(owner, organisation, email=user.email, role=Role.VIEWER)


@pytest.mark.django_db
def test_adding_an_existing_member_again_is_refused() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    member = make_member(organisation, Role.VIEWER)

    with pytest.raises(AlreadyMemberError):
        services.add_member(owner, organisation, email=member.email, role=Role.OWNER)


@pytest.mark.django_db
def test_owner_changes_a_members_role() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    target = make_membership(make_user(), organisation, Role.VIEWER)

    services.change_role(owner, target, Role.REVIEWER)

    target.refresh_from_db()
    assert target.role == Role.REVIEWER


@pytest.mark.django_db
def test_removing_the_last_owner_is_refused() -> None:
    organisation = make_organisation()
    owner = make_user()
    ownership = make_membership(owner, organisation, Role.OWNER)

    with pytest.raises(LastOwnerError):
        services.remove_member(owner, ownership)

    assert Membership.objects.filter(pk=ownership.pk).exists()


@pytest.mark.django_db
def test_demoting_the_last_owner_is_refused() -> None:
    organisation = make_organisation()
    owner = make_user()
    ownership = make_membership(owner, organisation, Role.OWNER)

    with pytest.raises(LastOwnerError):
        services.change_role(owner, ownership, Role.REVIEWER)

    ownership.refresh_from_db()
    assert ownership.role == Role.OWNER


@pytest.mark.django_db
def test_an_inactive_owner_does_not_count_towards_keeping_an_owner() -> None:
    organisation = make_organisation()
    owner = make_user()
    ownership = make_membership(owner, organisation, Role.OWNER)
    make_member(organisation, Role.OWNER, email="left@example.org")
    User.objects.filter(email="left@example.org").update(is_active=False)

    with pytest.raises(LastOwnerError):
        services.change_role(owner, ownership, Role.REVIEWER)

    ownership.refresh_from_db()
    assert ownership.role == Role.OWNER


@pytest.mark.django_db
def test_an_owner_can_be_removed_while_another_owner_remains() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    other_ownership = make_membership(make_user(), organisation, Role.OWNER)

    services.remove_member(owner, other_ownership)

    assert not Membership.objects.filter(pk=other_ownership.pk).exists()


@pytest.mark.django_db
def test_staff_create_an_organisation_and_become_its_owner() -> None:
    staff = make_user(is_staff=True)

    organisation = services.create_organisation(staff, name="Example", slug="example")

    assert Membership.objects.get(organisation=organisation).user == staff
    assert Membership.objects.get(organisation=organisation).role == Role.OWNER


@pytest.mark.django_db
def test_a_user_who_is_not_staff_cannot_create_an_organisation() -> None:
    with pytest.raises(StaffRequiredError):
        services.create_organisation(make_user(), name="Example", slug="example")

    assert not Organisation.objects.exists()


def organisation_whose_only_owner_is_inactive() -> Organisation:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER, email="left@example.org")
    User.objects.filter(email="left@example.org").update(is_active=False)
    return organisation


@pytest.mark.django_db
def test_staff_make_a_member_the_owner_of_an_organisation_whose_only_owner_is_inactive() -> None:
    organisation = organisation_whose_only_owner_is_inactive()
    reviewer = make_member(organisation, Role.REVIEWER)
    staff = make_user(is_staff=True)

    ownership = services.assign_owner(
        staff, organisation_slug=organisation.slug, email=reviewer.email
    )

    assert (ownership.user, ownership.role) == (reviewer, Role.OWNER)
    services.add_member(reviewer, organisation, email=make_user().email, role=Role.VIEWER)
    event = AuditEvent.objects.get(action=actions.OWNER_ASSIGNED)
    assert (event.actor, event.organisation) == (staff, organisation)
    assert event.data == {
        "user": str(reviewer.public_id),
        "role": "owner",
        "previous_role": "reviewer",
    }


@pytest.mark.django_db
def test_staff_make_a_user_who_is_not_a_member_an_owner() -> None:
    organisation = organisation_whose_only_owner_is_inactive()
    user = make_user()

    services.assign_owner(
        make_user(is_staff=True), organisation_slug=organisation.slug, email=user.email
    )

    assert Membership.objects.get(user=user, organisation=organisation).role == Role.OWNER
    assert AuditEvent.objects.get(action=actions.OWNER_ASSIGNED).data["previous_role"] is None


@pytest.mark.django_db
def test_staff_assign_an_owner_whose_address_is_typed_in_another_case() -> None:
    organisation = organisation_whose_only_owner_is_inactive()
    user = make_user("Next.Owner@example.org")

    ownership = services.assign_owner(
        make_user(is_staff=True),
        organisation_slug=organisation.slug,
        email="NEXT.OWNER@EXAMPLE.ORG",
    )

    assert (ownership.user, ownership.role) == (user, Role.OWNER)


@pytest.mark.django_db
def test_making_an_owner_an_owner_again_changes_nothing() -> None:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)

    services.assign_owner(
        make_user(is_staff=True), organisation_slug=organisation.slug, email=owner.email
    )

    assert not AuditEvent.objects.filter(action=actions.OWNER_ASSIGNED).exists()


@pytest.mark.django_db
def test_a_user_who_is_not_staff_cannot_assign_an_owner() -> None:
    organisation = organisation_whose_only_owner_is_inactive()
    member = make_member(organisation, Role.VIEWER)

    with pytest.raises(StaffRequiredError):
        services.assign_owner(member, organisation_slug=organisation.slug, email=member.email)

    assert Membership.objects.get(user=member).role == Role.VIEWER


@pytest.mark.django_db
def test_assigning_an_owner_to_an_unknown_organisation_is_refused() -> None:
    with pytest.raises(UnknownOrganisationError):
        services.assign_owner(
            make_user(is_staff=True), organisation_slug="no-such-organisation", email="x@x.org"
        )


@pytest.mark.django_db
def test_an_inactive_user_cannot_be_made_an_owner() -> None:
    organisation = organisation_whose_only_owner_is_inactive()

    with pytest.raises(UnknownUserError):
        services.assign_owner(
            make_user(is_staff=True), organisation_slug=organisation.slug, email="left@example.org"
        )


@pytest.mark.usefixtures("committed_db")
def test_two_owners_demoting_each_other_at_once_leave_one_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organisation = make_organisation()
    first, second = make_user(), make_user()
    first_ownership = make_membership(first, organisation, Role.OWNER)
    second_ownership = make_membership(second, organisation, Role.OWNER)
    # Each demotion waits, after its last-owner check, for the other to pass the same check.
    # With the owner rows locked the other cannot pass it until the first commits, so the wait
    # times out; without the lock both pass, and both demotions would go through.
    after_check = threading.Barrier(2, timeout=1)
    refuse_if_last_owner = services._refuse_if_last_owner

    def check_then_wait(membership: Membership) -> None:
        refuse_if_last_owner(membership)
        with contextlib.suppress(threading.BrokenBarrierError):
            after_check.wait()

    monkeypatch.setattr(services, "_refuse_if_last_owner", check_then_wait)
    outcomes = run_concurrently(
        lambda: services.change_role(first, second_ownership, Role.VIEWER),
        lambda: services.change_role(second, first_ownership, Role.VIEWER),
        caught=(AccountsError,),
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "LastOwnerError",
        "Membership",
    ]
    assert Membership.objects.filter(organisation=organisation, role=Role.OWNER).count() == 1


@pytest.mark.django_db
def test_flagging_an_organisation_for_evaluation_records_one_event() -> None:
    staff, organisation = make_user(is_staff=True), make_organisation()

    services.set_organisation_evaluation(staff, organisation, is_evaluation=True)

    assert Organisation.objects.get(pk=organisation.pk).is_evaluation
    event = AuditEvent.objects.get(action=actions.ORGANISATION_EVALUATION_CHANGED)
    assert (event.actor, event.organisation, event.data) == (
        staff,
        organisation,
        {"is_evaluation": True},
    )


@pytest.mark.django_db
def test_setting_the_evaluation_flag_an_organisation_has_records_nothing() -> None:
    organisation = make_organisation(is_evaluation=True)

    services.set_organisation_evaluation(make_user(is_staff=True), organisation, is_evaluation=True)

    assert not AuditEvent.objects.filter(action=actions.ORGANISATION_EVALUATION_CHANGED).exists()


@pytest.mark.django_db
def test_a_user_who_is_not_staff_cannot_flag_an_organisation_for_evaluation() -> None:
    organisation = make_organisation()

    with pytest.raises(StaffRequiredError):
        services.set_organisation_evaluation(make_user(), organisation, is_evaluation=True)

    assert not Organisation.objects.get(pk=organisation.pk).is_evaluation
