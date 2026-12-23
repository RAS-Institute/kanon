import pytest

from kanon.accounts.permissions import Capability, Role, role_has_capability

EXPECTED = {
    Role.OWNER: set(Capability),
    Role.REVIEWER: {
        Capability.READ,
        Capability.EXPORT,
        Capability.UPLOAD,
        Capability.RUN_ASSESSMENT,
        Capability.DECIDE,
    },
    Role.VIEWER: {Capability.READ, Capability.EXPORT},
}


@pytest.mark.parametrize("role", list(Role))
def test_each_role_has_exactly_the_capabilities_of_the_plan(role: Role) -> None:
    granted = {capability for capability in Capability if role_has_capability(role, capability)}

    assert granted == EXPECTED[role]


@pytest.mark.parametrize("capability", list(Capability))
def test_no_role_has_no_capability(capability: Capability) -> None:
    assert not role_has_capability(None, capability)
