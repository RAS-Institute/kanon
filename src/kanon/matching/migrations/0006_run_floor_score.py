# Additive, and it reverses. The run did not record
# its floor before; runs already ranked keep null, because nothing in Kanon has set a floor yet.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('matching', '0005_decision_examples_append_only'),
    ]

    operations = [
        migrations.AddField(
            model_name='assessmentrun',
            name='floor_score',
            field=models.FloatField(blank=True, null=True),
        ),
    ]
