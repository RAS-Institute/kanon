"""Add `AuditEvent.origin`: where the change came from (`kanon.audit.origins`).

Additive: the column is nullable and has no default, so adding it writes no row, which the
append-only triggers would refuse. Events written before it stay without an origin, because
what started them cannot be told now. Reversing drops the constraint and the column.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("audit", "0003_refuse_truncate")]

    operations = [
        migrations.AddField(
            model_name="auditevent",
            name="origin",
            field=models.CharField(
                choices=[
                    ("web", "Web"),
                    ("api", "API"),
                    ("cli", "Command line"),
                    ("worker", "Worker"),
                ],
                max_length=8,
                null=True,
            ),
        ),
        migrations.AddConstraint(
            model_name="auditevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("origin__in", ["web", "api", "cli", "worker"]),
                    ("origin__isnull", True),
                    _connector="OR",
                ),
                name="audit_auditevent_origin_valid",
            ),
        ),
    ]
