# Additive, and it reverses.
#
# A report already issued is given a rendering that waits, and its PDF is asked for from the page.
# The rows are written before the table has a deferred constraint: PostgreSQL alters no table with
# constraint checks outstanding.
#
# The PDF belongs to the organisation of its report (`same_organisation_foreign_key`).

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_user_email_unique_ignoring_case'),
        ('reports', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='PdfRendering',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('state', models.CharField(choices=[('pending', 'Being prepared'), ('ready', 'Ready'), ('failed', 'Not prepared')], default='pending', max_length=10)),
                ('storage_name', models.CharField(blank=True, editable=False, max_length=32)),
                ('sha256', models.CharField(blank=True, max_length=64)),
                ('failure_reason', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('organisation', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='accounts.organisation')),
                ('report', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='pdf', to='reports.gapreport')),
            ],
            options={
                'ordering': ('organisation_id', 'id'),
                'constraints': [models.CheckConstraint(condition=models.Q(('state__in', ['pending', 'ready', 'failed'])), name='reports_pdfrendering_state_valid'), models.CheckConstraint(condition=models.Q(models.Q(('failure_reason__gt', ''), ('state', 'failed')), models.Q(models.Q(('state', 'failed'), _negated=True), ('failure_reason', '')), _connector='OR'), name='reports_pdfrendering_reason_only_when_failed'), models.CheckConstraint(condition=models.Q(models.Q(('sha256__regex', '^[0-9a-f]{64}$'), ('state', 'ready'), ('storage_name__regex', '^[0-9a-f]{32}$')), models.Q(models.Q(('state', 'ready'), _negated=True), ('sha256', ''), ('storage_name', '')), _connector='OR'), name='reports_pdfrendering_file_only_when_ready'), models.UniqueConstraint(condition=models.Q(('storage_name', ''), _negated=True), fields=('storage_name',), name='reports_pdfrendering_storage_name_unique')],
            },
        ),
        migrations.RunSQL(
            sql=(
                "INSERT INTO reports_pdfrendering (organisation_id, report_id, state, "
                "storage_name, sha256, failure_reason, created_at) "
                "SELECT organisation_id, id, 'pending', '', '', '', now() "
                "FROM reports_gapreport ORDER BY id"
            ),
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql=[
                'ALTER TABLE "reports_gapreport" ADD CONSTRAINT "reports_pdfrendering_report_id_organisation_key" UNIQUE ("organisation_id", "id")',
                'ALTER TABLE "reports_pdfrendering" ADD CONSTRAINT "reports_pdfrendering_report_id_same_organisation" FOREIGN KEY ("organisation_id", "report_id") REFERENCES "reports_gapreport" ("organisation_id", "id") DEFERRABLE INITIALLY DEFERRED',
            ],
            reverse_sql=[
                'ALTER TABLE "reports_pdfrendering" DROP CONSTRAINT "reports_pdfrendering_report_id_same_organisation"',
                'ALTER TABLE "reports_gapreport" DROP CONSTRAINT "reports_pdfrendering_report_id_organisation_key"',
            ],
        ),
    ]
