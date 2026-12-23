"""The one statement of "active staff, or the operator at the command line",
which the services of `accounts` and `ai` both ask."""

import pytest

from kanon.accounts.services import is_staff_or_operator
from kanon.audit.origins import Origin, declared_origin
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_active_staff_may_act_as_staff() -> None:
    assert is_staff_or_operator(make_user(is_staff=True))


def test_deactivated_staff_and_other_users_may_not() -> None:
    assert not is_staff_or_operator(make_user(is_staff=True, is_active=False))
    assert not is_staff_or_operator(make_user())


def test_no_actor_at_the_command_line_is_the_operator() -> None:
    with declared_origin(Origin.CLI):
        assert is_staff_or_operator(None)


@pytest.mark.parametrize("origin", [Origin.WEB, Origin.API, Origin.WORKER])
def test_no_actor_from_any_other_origin_is_nobody(origin: Origin) -> None:
    with declared_origin(origin):
        assert not is_staff_or_operator(None)
