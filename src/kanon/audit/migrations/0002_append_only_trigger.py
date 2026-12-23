"""Make the audit log append-only in the database: refuse every UPDATE and DELETE of a row.

The refusal lives in PostgreSQL rather than in Python so that it holds for every client of the
database that does not own the table, including a queryset `update()`, raw SQL and a shell
session. The table's owner, which today is the application's own role, can still disable the
trigger (`ALTER TABLE ... DISABLE TRIGGER`); `AuditEvent` says what closing that would take.
Reversing the migration drops the trigger and its function and nothing else.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION audit_auditevent_refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit events are append-only: % of audit_auditevent is refused', TG_OP;
END;
$$;

CREATE TRIGGER audit_auditevent_append_only
BEFORE UPDATE OR DELETE ON audit_auditevent
FOR EACH ROW EXECUTE FUNCTION audit_auditevent_refuse_change();
"""

DROP = """
DROP TRIGGER audit_auditevent_append_only ON audit_auditevent;
DROP FUNCTION audit_auditevent_refuse_change();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]

    operations = [migrations.RunSQL(sql=CREATE, reverse_sql=DROP)]
