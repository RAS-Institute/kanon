"""Roles in an organisation and what each may do: one literal table. Also the scopes an API
token can carry, and who may hold each: a second literal table.

The table is the single statement of who may do what inside an organisation. Services check it
before acting (`kanon.accounts.services`), and views check it again through
`kanon.web.mixins.RoleRequiredMixin` so that a refused action shows no form in the first place.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from django.db import models
from django.utils.translation import gettext_lazy as _


class Role(models.TextChoices):
    OWNER = "owner", _("Owner")
    REVIEWER = "reviewer", _("Reviewer")
    VIEWER = "viewer", _("Viewer")


class Capability(models.TextChoices):
    READ = "read", _("Read the organisation's documents, proposals and reports")
    EXPORT = "export", _("Export reports")
    UPLOAD = "upload", _("Upload and delete documents")
    RUN_ASSESSMENT = "run_assessment", _("Start assessment runs")
    DECIDE = "decide", _("Accept or reject proposed evidence")
    IMPORT_GOLD_SET = "import_gold_set", _("Import a gold set, with labels stored as members' own")
    MANAGE_MEMBERS = "manage_members", _("Invite and remove members and change their roles")


ROLE_CAPABILITIES: dict[Role, frozenset[Capability]] = {
    Role.OWNER: frozenset(Capability),
    Role.REVIEWER: frozenset(
        {
            Capability.READ,
            Capability.EXPORT,
            Capability.UPLOAD,
            Capability.RUN_ASSESSMENT,
            Capability.DECIDE,
        }
    ),
    Role.VIEWER: frozenset({Capability.READ, Capability.EXPORT}),
}


def role_has_capability(role: Role | None, capability: Capability) -> bool:
    """Whether the role grants the capability; no role (not a member) grants none.

    The only statement of this rule: services, view mixins and templates' flags all ask here.
    """
    return role is not None and capability in ROLE_CAPABILITIES[role]


class Scope(models.TextChoices):
    """What an API token may be used for. The set is literal: a token never carries another."""

    CATALOGUE_WRITE = "catalogue:write", _("Upload catalogue bundles")
    CATALOGUE_READ = "catalogue:read", _("Read catalogue versions")
    REPORTS_READ = "reports:read", _("Read gap reports")
    EVALUATION_RUN = "evaluation:run", _("Start evaluation runs")


@dataclass(frozen=True)
class TokenHolder:
    """What decides the scopes an API token may carry: whether its user is active staff (as
    `is_active_staff` answers) and the organisation the token is bound to, of which the user is
    a member (`kanon.accounts.tokens` checks the membership before it asks here)."""

    is_active_staff: bool
    bound_to_organisation: bool
    bound_to_evaluation_organisation: bool


# Who may hold each scope. Checked when a token is issued and again each time it is used, so a
# user who loses staff status, or an organisation that stops being an evaluation organisation,
# takes the scope away from tokens already issued.
SCOPE_HOLDERS: dict[Scope, Callable[[TokenHolder], bool]] = {
    # The catalogue is shared by every organisation (docs/ARCHITECTURE.md section 5): only staff
    # change it.
    Scope.CATALOGUE_WRITE: lambda holder: holder.is_active_staff,
    Scope.CATALOGUE_READ: lambda _holder: True,
    # Reports belong to an organisation, so the token must act in one.
    Scope.REPORTS_READ: lambda holder: holder.bound_to_organisation,
    # Evaluation must not be reachable from an ordinary organisation (docs/ARCHITECTURE.md
    # section 4).
    Scope.EVALUATION_RUN: lambda holder: (
        holder.is_active_staff or holder.bound_to_evaluation_organisation
    ),
}


def scopes_held_by(holder: TokenHolder) -> frozenset[Scope]:
    """The scopes a token of this holder may carry; the only reading of `SCOPE_HOLDERS`."""
    return frozenset(scope for scope, may_hold in SCOPE_HOLDERS.items() if may_hold(holder))


class StaffFlags(Protocol):
    """The two flags that make a user active staff: a `User`, or the anonymous user of a
    request that is not logged in."""

    @property
    def is_active(self) -> bool: ...

    @property
    def is_staff(self) -> bool: ...


def is_active_staff(user: StaffFlags) -> bool:
    """Whether the user is active staff, who configure what organisations share (users, the
    catalogue, model providers). The only statement of this rule: service checks, selectors, the
    staff view mixin, the navigation and the scopes of API tokens (`TokenHolder`) ask here."""
    return user.is_active and user.is_staff


class SuperuserFlags(Protocol):
    """The two flags that make a user an active superuser."""

    @property
    def is_active(self) -> bool: ...

    @property
    def is_superuser(self) -> bool: ...


def is_active_superuser(user: SuperuserFlags) -> bool:
    """Whether the user is an active superuser, who alone may change user accounts. The only
    statement of this rule: the account services and the user admin ask here."""
    return user.is_active and user.is_superuser
