# Additive, and it reverses.
#
# The constraint is NOT VALID: the database refuses a longer note from now on and does not check
# the decisions already stored. One of them with a longer note could not be shortened, because
# decisions are never changed (0003), and would otherwise stop this migration.

from django.contrib.postgres.operations import AddConstraintNotValid
from django.db import migrations, models
from django.db.models.functions import Length
from django.db.models.lookups import LessThanOrEqual


class Migration(migrations.Migration):

    dependencies = [
        ('matching', '0007_run_document_count'),
    ]

    operations = [
        migrations.AlterField(
            model_name='decision',
            name='note',
            field=models.TextField(blank=True, max_length=2000),
        ),
        AddConstraintNotValid(
            model_name='decision',
            constraint=models.CheckConstraint(
                condition=LessThanOrEqual(Length('note'), 2000),
                name='matching_decision_note_length',
            ),
        ),
    ]
