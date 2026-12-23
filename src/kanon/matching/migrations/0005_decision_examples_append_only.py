# Written by hand. Additive, and it reverses.
#
# A decision's evidence examples are half of what an acceptance records, and coverage reads
# them, so they are as fixed as the decision row that 0003 protects (docs/ARCHITECTURE.md section 4:
# decisions are events, never updated). They live in the many-to-many table
# `matching_decision_evidence_examples`, which 0003 left unguarded. Here the database refuses:
#
# - an INSERT for a decision that this transaction did not record. `decide` records the
#   decision and its examples in one transaction; a later transaction cannot add to them.
# - any UPDATE, with 0003's function, which names the table in its message.
# - a DELETE while the decision still exists, checked at commit as 0003 checks the decision's
#   own DELETE, because Django deletes the example rows before the decision when a document
#   and its proposals go.
#
# "Recorded by this transaction" is read from the decision row's `xmin`: the transaction id
# that inserted it, or the id of one of its subtransactions (a savepoint) when `decide` runs
# inside an outer transaction. `pg_xact_status` answers 'in progress' for both while the
# transaction runs, and only this transaction's uncommitted rows are visible to it. A row too
# old for its status to be kept gives NULL, which is refused as any committed decision is.
#
# What this enforces is therefore that a transaction with the decision's id is still running,
# and the id is worked out, not read. `xmin` holds its low 32 bits, `pg_xact_status`
# takes all 64, and the high ones are taken from the current transaction's id. That is right for
# a decision less than 2^31 transactions old. The low bits come round again every 2^32
# transactions, so an INSERT for a decision about that old, or a multiple of it, would be let
# through while a transaction with the same low bits happens to run. Nothing in Kanon adds an
# example to an earlier decision, so the gap is stated here and not closed.

from django.db import migrations

DECISION_EXAMPLES_APPEND_ONLY = """
CREATE FUNCTION matching_decision_recorded_by_this_transaction(decision bigint)
RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE
    inserted_by xid;
    current_id bigint := pg_current_xact_id()::text::bigint;
    candidate bigint;
BEGIN
    SELECT xmin INTO inserted_by FROM matching_decision WHERE id = decision;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    candidate := (current_id & ~4294967295::bigint) | inserted_by::text::bigint;
    IF candidate > current_id + 2147483648 THEN
        candidate := candidate - 4294967296;
    END IF;
    RETURN coalesce(pg_xact_status(candidate::text::xid8) = 'in progress', false);
END;
$$;

CREATE FUNCTION matching_decision_examples_refuse_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT matching_decision_recorded_by_this_transaction(NEW.decision_id) THEN
        RAISE EXCEPTION
            'review decisions are append-only: the evidence examples of decision % are fixed when it is recorded',
            NEW.decision_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER matching_decision_examples_no_insert
BEFORE INSERT ON matching_decision_evidence_examples
FOR EACH ROW EXECUTE FUNCTION matching_decision_examples_refuse_insert();

CREATE TRIGGER matching_decision_examples_no_update
BEFORE UPDATE ON matching_decision_evidence_examples
FOR EACH ROW EXECUTE FUNCTION matching_decision_refuse_update();

CREATE FUNCTION matching_decision_examples_refuse_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM matching_decision WHERE id = OLD.decision_id) THEN
        RAISE EXCEPTION
            'review decisions are append-only: DELETE of % is refused while its decision exists',
            TG_TABLE_NAME;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER matching_decision_examples_deleted_with_decision
AFTER DELETE ON matching_decision_evidence_examples
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION matching_decision_examples_refuse_delete();
"""

DROP_DECISION_EXAMPLES_APPEND_ONLY = """
DROP TRIGGER matching_decision_examples_deleted_with_decision
    ON matching_decision_evidence_examples;
DROP FUNCTION matching_decision_examples_refuse_delete();
DROP TRIGGER matching_decision_examples_no_update ON matching_decision_evidence_examples;
DROP TRIGGER matching_decision_examples_no_insert ON matching_decision_evidence_examples;
DROP FUNCTION matching_decision_examples_refuse_insert();
DROP FUNCTION matching_decision_recorded_by_this_transaction(bigint);
"""


class Migration(migrations.Migration):

    dependencies = [
        ('matching', '0004_rationales'),
    ]

    operations = [
        migrations.RunSQL(
            sql=DECISION_EXAMPLES_APPEND_ONLY, reverse_sql=DROP_DECISION_EXAMPLES_APPEND_ONLY
        ),
    ]
