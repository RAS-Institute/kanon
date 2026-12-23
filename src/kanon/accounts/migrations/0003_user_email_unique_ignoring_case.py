"""One account per mailbox: user email addresses are unique whatever their letter case.

Before the constraint is added, existing rows are checked: if two users' addresses differ only
in case, the migration stops and names how many such addresses there are, so that an operator
merges or renames the accounts by hand. It never picks one to keep. Reversing drops the
constraint and changes no row.
"""

from django.db import migrations, models
from django.db.models import Count
from django.db.models.functions import Lower


class CaseVariantEmailsError(RuntimeError):
    def __init__(self, count: int) -> None:
        super().__init__(
            f"{count} email address(es) belong to more than one user when letter case is "
            "ignored. Rename or merge those accounts, then run this migration again. Find them "
            "with: User.objects.annotate(e=Lower('email')).values('e')"
            ".annotate(n=Count('id')).filter(n__gt=1)"
        )


def refuse_case_variant_emails(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    shared = (
        User.objects.annotate(email_lower=Lower("email"))
        .values("email_lower")
        .annotate(users=Count("id"))
        .filter(users__gt=1)
        .count()
    )
    if shared:
        raise CaseVariantEmailsError(shared)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_apitoken"),
    ]

    operations = [
        migrations.RunPython(refuse_case_variant_emails, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="user",
            constraint=models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_email_unique_ignoring_case",
                violation_error_message="A user with this email address already exists.",
            ),
        ),
    ]
