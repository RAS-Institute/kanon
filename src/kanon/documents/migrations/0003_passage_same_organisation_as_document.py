from django.db import migrations

# The SQL `kanon.accounts.scoping.same_organisation_foreign_key("documents_passage",
# "document_id", "documents_document")` produced when this migration was written, copied
# literally: a migration is fixed history, so a later change to the helper must not change what
# this migration applied or what its reverse drops.
# tests/test_same_organisation_keys.py fails if the helper and this SQL part.


class Migration(migrations.Migration):
    """The database refuses a passage whose document belongs to another organisation."""

    dependencies = [
        ("documents", "0002_failure_reason_only_when_failed"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                'ALTER TABLE "documents_document" ADD CONSTRAINT '
                '"documents_passage_document_id_organisation_key" '
                'UNIQUE ("organisation_id", "id")',
                'ALTER TABLE "documents_passage" ADD CONSTRAINT '
                '"documents_passage_document_id_same_organisation" '
                'FOREIGN KEY ("organisation_id", "document_id") '
                'REFERENCES "documents_document" ("organisation_id", "id") '
                "DEFERRABLE INITIALLY DEFERRED",
            ],
            reverse_sql=[
                'ALTER TABLE "documents_passage" DROP CONSTRAINT '
                '"documents_passage_document_id_same_organisation"',
                'ALTER TABLE "documents_document" DROP CONSTRAINT '
                '"documents_passage_document_id_organisation_key"',
            ],
        ),
    ]
