# Additive, and it reverses. A run did not record how
# many documents it was created with, so an existing one is given the number it still holds: a
# document deleted before this migration cannot be counted any more.

from django.db import migrations, models

COUNT_DOCUMENTS = """
UPDATE matching_assessmentrun AS run
SET document_count = (SELECT count(*) FROM matching_rundocument WHERE run_id = run.id)
"""


class Migration(migrations.Migration):

    dependencies = [
        ('matching', '0006_run_floor_score'),
    ]

    operations = [
        migrations.AddField(
            model_name='assessmentrun',
            name='document_count',
            field=models.PositiveIntegerField(default=0),
            preserve_default=False,
        ),
        migrations.RunSQL(sql=COUNT_DOCUMENTS, reverse_sql=migrations.RunSQL.noop),
    ]
