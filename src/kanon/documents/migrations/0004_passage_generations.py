from django.db import migrations, models

# Every parser's output was version "1" when versions were introduced. The
# value is written out rather than imported: a migration must not change when the application's
# constants do.
BACKFILL = """
UPDATE documents_document SET parser_version = '1' WHERE chunker_version <> '';
UPDATE documents_passage AS passage
   SET chunker_version = document.chunker_version, parser_version = '1'
  FROM documents_document AS document
 WHERE passage.document_id = document.id;
"""

# Undoing this migration returns to one set of passages per document, unique on (document,
# ordinal), and to a reason on `failed` documents only. The passages of every generation but
# the current one are derived data the older schema cannot hold, so they go; a `ready`
# document's note of a failed later reading goes with them.
KEEP_ONLY_CURRENT_GENERATION = """
DELETE FROM documents_passage AS passage
 USING documents_document AS document
 WHERE passage.document_id = document.id
   AND (passage.chunker_version <> document.chunker_version
        OR passage.parser_version <> document.parser_version);
UPDATE documents_document SET failure_reason = '' WHERE state = 'ready';
"""

HAS_GENERATION = ~models.Q(chunker_version="") & ~models.Q(parser_version="")
NO_GENERATION = models.Q(chunker_version="", parser_version="")


class Migration(migrations.Migration):
    """Passages form generations by chunker and parser version, backfilled from each
    document's chunker version; a failed reading of a document with a generation keeps it."""

    dependencies = [
        ("documents", "0003_passage_same_organisation_as_document"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="parser_version",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name="passage",
            name="chunker_version",
            field=models.CharField(default="", max_length=20),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="passage",
            name="parser_version",
            field=models.CharField(default="", max_length=20),
            preserve_default=False,
        ),
        migrations.RunSQL(sql=BACKFILL, reverse_sql=migrations.RunSQL.noop),
        migrations.AlterField(
            model_name="document",
            name="failure_reason",
            field=models.TextField(blank=True, verbose_name="why the latest reading failed"),
        ),
        migrations.RemoveConstraint(
            model_name="document",
            name="documents_document_reason_only_when_failed",
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.CheckConstraint(
                condition=(models.Q(state="failed") & ~models.Q(failure_reason=""))
                | models.Q(state="ready")
                | (models.Q(state__in=("uploaded", "parsing")) & models.Q(failure_reason="")),
                name="documents_document_reason_only_after_a_failed_reading",
            ),
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.CheckConstraint(
                condition=NO_GENERATION | HAS_GENERATION,
                name="documents_document_generation_whole",
            ),
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.CheckConstraint(
                condition=(models.Q(state="ready") & HAS_GENERATION)
                | (models.Q(state="failed") & NO_GENERATION)
                | models.Q(state__in=("uploaded", "parsing")),
                name="documents_document_generation_matches_state",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="passage",
            name="documents_passage_unique_ordinal",
        ),
        migrations.AddConstraint(
            model_name="passage",
            constraint=models.UniqueConstraint(
                fields=("document", "chunker_version", "parser_version", "ordinal"),
                name="documents_passage_unique_ordinal_in_generation",
            ),
        ),
        migrations.AddConstraint(
            model_name="passage",
            constraint=models.CheckConstraint(
                condition=HAS_GENERATION, name="documents_passage_has_generation"
            ),
        ),
        migrations.AlterModelOptions(
            name="passage",
            options={"ordering": ("document_id", "chunker_version", "parser_version", "ordinal")},
        ),
        # Last, so that it runs first when the migration is undone.
        migrations.RunSQL(sql=migrations.RunSQL.noop, reverse_sql=KEEP_ONLY_CURRENT_GENERATION),
    ]
