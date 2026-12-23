"""Errors raised by accounts, organisations, memberships and organisation scoping."""

from collections.abc import Sequence

from django.utils.translation import gettext as _


class AccountsError(Exception):
    """Base class: an account or organisation operation was refused."""


class UnscopedQueryError(AccountsError):
    """An organisation-owned table was queried without `.for_organisation(organisation)`."""

    def __init__(self, model_label: str) -> None:
        super().__init__(
            f"{model_label} is organisation-owned: query it through "
            f"{model_label}.objects.for_organisation(organisation), or through "
            "all_organisations where reading every organisation's rows is intended."
        )


class MissingOrganisationError(AccountsError):
    """An organisation-owned row was saved without an organisation."""

    def __init__(self, model_label: str) -> None:
        super().__init__(f"A {model_label} row cannot be saved without an organisation.")


class OrganisationChangeError(AccountsError):
    """A scoped `update()` tried to move rows to another organisation."""

    def __init__(self, model_label: str) -> None:
        super().__init__(
            f"{model_label} rows cannot change organisation through update(): a row belongs to "
            "the organisation that created it."
        )


class AppendOnlyError(AccountsError):
    """A row of an append-only table was about to be saved again or deleted
    (`kanon.accounts.append_only`): a decision, an upload or an issued report. A later one is a
    new row, and the one there stays as history (docs/ARCHITECTURE.md constraint 7 and
    section 4)."""

    def __init__(self, model_label: str) -> None:
        super().__init__(f"{model_label} rows are append-only: add a new row instead.")


class CapabilityRequiredError(AccountsError):
    """The acting user is not an active member of the organisation whose role grants the
    capability. `capability` names the one refused, for a caller that reports it."""

    def __init__(self, capability: str) -> None:
        super().__init__(_("Your role in this organisation does not allow this action."))
        self.capability = capability


class NotMemberError(AccountsError):
    """The acting user is not an active member of the organisation."""

    def __init__(self) -> None:
        super().__init__(_("You are not a member of this organisation."))


class LastOwnerError(AccountsError):
    """The change would leave the organisation without an owner."""

    def __init__(self) -> None:
        super().__init__(_("An organisation must keep at least one owner."))


class UnknownUserError(AccountsError):
    """No active user has the email address given."""

    def __init__(self) -> None:
        super().__init__(_("No user with this email address exists. Ask staff to create one."))


class AlreadyMemberError(AccountsError):
    """The user is already a member of the organisation."""

    def __init__(self) -> None:
        super().__init__(_("This user is already a member of the organisation."))


class StaffRequiredError(AccountsError):
    """Only staff may do this: create an organisation, change whether it is for evaluation, or
    assign an owner. The message says which."""

    def __init__(self, refusal: str) -> None:
        super().__init__(refusal)


class SuperuserRequiredError(AccountsError):
    """Only an active superuser may change a user account: create or delete it, or change its
    flags, groups, permissions, password or email address. Each of these is a
    way to superuser, so staff who are not superusers may do none of them. The message says
    which change was refused."""

    def __init__(self, refusal: str) -> None:
        super().__init__(refusal)


class UnknownOrganisationError(AccountsError):
    """No organisation has the slug given."""

    def __init__(self, slug: str) -> None:
        super().__init__(_("No organisation has the slug %(slug)s.") % {"slug": slug})


class WrongPasswordError(AccountsError):
    """A user changing their own password did not give their current one."""

    def __init__(self) -> None:
        super().__init__(_("Your current password was entered incorrectly."))


class PasswordChangedError(AccountsError):
    """The acting user's password was changed after they were authenticated, so what they were
    authenticated with no longer lets them act."""

    def __init__(self) -> None:
        super().__init__(_("Your password was changed in the meantime. Log in again."))


class EmailInUseError(AccountsError):
    """Another user already has the email address."""

    def __init__(self, email: str) -> None:
        super().__init__(
            _("A user with the email address %(email)s already exists.") % {"email": email}
        )


class PasswordsDifferError(AccountsError):
    """The password and its confirmation differ."""

    def __init__(self) -> None:
        super().__init__(_("The two passwords differ."))


class WeakPasswordError(AccountsError):
    """The password fails a password validator; the message says which and why."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__(" ".join(reasons))


class NoScopeError(AccountsError):
    """An API token was requested without any scope."""

    def __init__(self) -> None:
        super().__init__(_("Choose at least one scope for the token."))


class ScopeNotHeldError(AccountsError):
    """The user may not hold a scope on a token bound as requested (`SCOPE_HOLDERS`)."""

    def __init__(self, scopes: Sequence[str]) -> None:
        super().__init__(
            _("You may not hold these scopes on this token: %(scopes)s.")
            % {"scopes": ", ".join(scopes)}
        )
        self.scopes = list(scopes)


class NotTokenOwnerError(AccountsError):
    """Only the user an API token belongs to may revoke it as their own; a superuser revokes
    anyone's in the admin."""

    def __init__(self) -> None:
        super().__init__(_("This token belongs to another user."))
