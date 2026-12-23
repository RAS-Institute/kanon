"""Who may sign off catalogue records and publish versions: one statement of the rule.

The catalogue is shared by every organisation, so the right comes from the user's own flags,
not from a role in an organisation. Drafts are shown to staff only
(`selectors.visible_versions`), so a validator who is not staff could not read what they sign.
"""

from kanon.accounts.models import User
from kanon.accounts.permissions import is_active_staff


def is_catalogue_validator(user: User) -> bool:
    return is_active_staff(user) and user.is_validator
