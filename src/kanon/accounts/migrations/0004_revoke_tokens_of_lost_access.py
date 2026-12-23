"""Revoke the API tokens of people who had lost access before losing it revoked them.

Deactivating a user and removing a membership now revoke the tokens concerned. Tokens
whose user lost access earlier were only refused at use, and would work again once the user was
reactivated or added again. This revokes the unrevoked tokens that
`kanon.accounts.tokens` refuses for that reason: those of an inactive user, and those bound to an
organisation their user is not a member of. An active user's token bound to no organisation, or
to one they are a member of, is left alone, also when they may no longer hold its scopes.

No audit event is recorded. The log is written only through `kanon.audit.services.record`, which
is application code that a migration does not import, and an event must name the origin
its entry point declared, which a migration has none of. A token revoked here has a `revoked_at`
and no `api_token.revoked` event.

Reversing does nothing: a revoked token is never restored.
"""

from django.db import migrations
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone


def revoke_tokens_of_lost_access(apps, schema_editor):
    ApiToken = apps.get_model("accounts", "ApiToken")
    Membership = apps.get_model("accounts", "Membership")
    membership = Membership.objects.filter(
        user_id=OuterRef("user_id"), organisation_id=OuterRef("organisation_id")
    )
    ApiToken.objects.filter(
        Q(user__is_active=False) | Q(organisation__isnull=False) & ~Exists(membership),
        revoked_at__isnull=True,
    ).update(revoked_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_user_email_unique_ignoring_case")]

    operations = [migrations.RunPython(revoke_tokens_of_lost_access, migrations.RunPython.noop)]
