"""`manage.py addowner`: the way back in for an organisation with no active owner left."""

import pytest
from django.core.management import CommandError, call_command

from kanon.accounts.models import Membership, User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import make_member, make_organisation, make_user


@pytest.mark.django_db
def test_addowner_makes_a_user_the_owner_of_an_organisation_with_no_active_owner() -> None:
    organisation = make_organisation()
    make_member(organisation, Role.OWNER, email="left@example.org")
    User.objects.filter(email="left@example.org").update(is_active=False)
    user = make_user("new.owner@example.org")

    call_command("addowner", organisation.slug, "new.owner@example.org")

    assert Membership.objects.get(user=user, organisation=organisation).role == Role.OWNER
    event = AuditEvent.objects.get(action=actions.OWNER_ASSIGNED)
    assert (event.actor, event.organisation) == (None, organisation)


@pytest.mark.django_db
def test_addowner_refuses_an_unknown_organisation() -> None:
    make_user("new.owner@example.org")

    with pytest.raises(CommandError, match="no-such-organisation"):
        call_command("addowner", "no-such-organisation", "new.owner@example.org")

    assert not Membership.objects.exists()


@pytest.mark.django_db
def test_addowner_records_the_operator_at_the_command_line() -> None:
    organisation = make_organisation()
    make_user("owner@example.org")

    call_command("addowner", organisation.slug, "owner@example.org")

    event = AuditEvent.objects.get(action=actions.OWNER_ASSIGNED)
    assert (event.actor, event.origin) == (None, Origin.CLI)
