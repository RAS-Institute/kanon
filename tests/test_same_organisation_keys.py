"""Every foreign key from an organisation-scoped model to another is backed in the database by
the composite same-organisation key (`kanon.accounts.scoping.same_organisation_foreign_key`).

The key is added by a line in the migration that creates the relation; nothing else fails when
that line is left out, and a scoped row could then point at another organisation's row.
"""

import pytest
from django.apps import apps
from django.db import connection, migrations
from django.db.migrations.loader import MigrationLoader
from django.db.models import ForeignKey, Model

from kanon.accounts.scoping import OrganisationScoped, same_organisation_foreign_key
from tests.accounts.scoped_model import (
    ScopedNote,
    ScopedReply,
    reverse_reply_note_constraint,
    scoped_note_table,
)

# A foreign key on (organisation_id, <column>) of the child, referencing (organisation_id, id)
# of the parent, column for column.
SAME_ORGANISATION_KEY = """
    SELECT 1 FROM pg_constraint AS c
    WHERE c.contype = 'f'
      AND c.conrelid = %(table)s::regclass
      AND c.confrelid = %(parent_table)s::regclass
      AND ARRAY(
          SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY AS k(attnum, position)
          JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
          ORDER BY k.position
      ) = %(columns)s
      AND ARRAY(
          SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY AS k(attnum, position)
          JOIN pg_attribute AS a ON a.attrelid = c.confrelid AND a.attnum = k.attnum
          ORDER BY k.position
      ) = ARRAY['organisation_id', 'id']
"""


def missing_same_organisation_keys(models: list[type[Model]]) -> list[str]:
    """Each foreign key from one of the scoped models to a scoped model that the database does
    not back with the same-organisation key, as `<child table>.<column>`."""
    missing = []
    with connection.cursor() as cursor:
        for table, column, parent_table in _scoped_relations(models):
            cursor.execute(
                SAME_ORGANISATION_KEY,
                {
                    "table": table,
                    "parent_table": parent_table,
                    "columns": ["organisation_id", column],
                },
            )
            if cursor.fetchone() is None:
                missing.append(f"{table}.{column}")
    return missing


def _scoped_relations(models: list[type[Model]]) -> list[tuple[str, str, str]]:
    """(child table, column, parent table) of each foreign key between scoped models."""
    return [
        (model._meta.db_table, field.column, parent._meta.db_table)
        for model in models
        if issubclass(model, OrganisationScoped)
        for field in model._meta.concrete_fields
        if isinstance(field, ForeignKey)
        and isinstance(parent := field.remote_field.model, type)
        and issubclass(parent, OrganisationScoped)
    ]


@pytest.mark.django_db
def test_every_scoped_to_scoped_foreign_key_has_the_same_organisation_key() -> None:
    models = list(apps.get_models())
    assert _scoped_relations(models), "no scoped-to-scoped relation found: the check checks nothing"

    assert missing_same_organisation_keys(models) == []


@pytest.mark.django_db
def test_a_scoped_relation_without_the_key_is_reported() -> None:
    with scoped_note_table():
        assert missing_same_organisation_keys([ScopedNote, ScopedReply]) == []

        reverse_reply_note_constraint()

        assert missing_same_organisation_keys([ScopedNote, ScopedReply]) == [
            "scoping_tests_scopedreply.note_id"
        ]


# Each migration that adds a same-organisation key, with the relations it adds them to, in the
# order of its operations. The migration holds the helper's SQL literally; the pin below
# fails if they part.
SAME_ORGANISATION_MIGRATIONS = {
    ("documents", "0003_passage_same_organisation_as_document"): (
        ("documents_passage", "document_id", "documents_document"),
    ),
    ("matching", "0001_initial"): (
        ("matching_passageembedding", "passage_id", "documents_passage"),
    ),
    ("matching", "0002_assessment_runs"): (
        ("matching_rundocument", "run_id", "matching_assessmentrun"),
        ("matching_rundocument", "document_id", "documents_document"),
        ("matching_proposal", "run_id", "matching_assessmentrun"),
        ("matching_proposal", "passage_id", "documents_passage"),
    ),
    ("matching", "0003_review_decisions"): (
        ("matching_decision", "proposal_id", "matching_proposal"),
    ),
    ("matching", "0004_rationales"): (("matching_rationale", "proposal_id", "matching_proposal"),),
    ("matching", "0009_embedding_failure"): (
        ("matching_embeddingfailure", "document_id", "documents_document"),
    ),
    ("reports", "0001_initial"): (("reports_gapreport", "run_id", "matching_assessmentrun"),),
    ("reports", "0002_pdf_rendering"): (
        ("reports_pdfrendering", "report_id", "reports_gapreport"),
    ),
    ("evaluation", "0001_initial"): (
        ("evaluation_goldsetdocument", "gold_set_id", "evaluation_goldset"),
        ("evaluation_goldsetdocument", "document_id", "documents_document"),
        ("evaluation_goldlabel", "gold_set_id", "evaluation_goldset"),
        ("evaluation_goldlabel", "passage_id", "documents_passage"),
        ("evaluation_goldreading", "gold_set_id", "evaluation_goldset"),
        ("evaluation_goldreading", "document_id", "documents_document"),
    ),
    ("evaluation", "0002_evaluation_runs"): (
        ("evaluation_evaluationrun", "gold_set_id", "evaluation_goldset"),
    ),
}


def same_organisation_operations() -> dict[tuple[str, str], list[migrations.RunSQL]]:
    """The operations of each migration on disk that add a same-organisation key, in order."""
    found: dict[tuple[str, str], list[migrations.RunSQL]] = {}
    for key, migration in MigrationLoader(None, ignore_no_migrations=True).disk_migrations.items():
        for operation in migration.operations:
            if isinstance(operation, migrations.RunSQL) and "_same_organisation" in str(
                operation.sql
            ):
                found.setdefault(key, []).append(operation)
    return found


def test_every_same_organisation_migration_holds_the_sql_the_helper_produces() -> None:
    operations = same_organisation_operations()

    assert set(operations) == set(SAME_ORGANISATION_MIGRATIONS)
    for key, relations in SAME_ORGANISATION_MIGRATIONS.items():
        expected = [same_organisation_foreign_key(*relation) for relation in relations]
        assert [(each.sql, each.reverse_sql) for each in operations[key]] == [
            (each.sql, each.reverse_sql) for each in expected
        ], key
