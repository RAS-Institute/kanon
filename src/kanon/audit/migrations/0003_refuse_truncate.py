"""Refuse TRUNCATE of the audit log as well: a statement that empties the table fires no row
trigger, so migration 0002 alone let one statement erase the whole history.

The trigger reuses 0002's function, which raises for whatever operation fired it. Reversing
this migration drops this trigger only.

The triggers bind every client that does not own the table. The table's owner, which today is
the application's own role, can still disable them (`ALTER TABLE ... DISABLE TRIGGER`).
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER audit_auditevent_refuse_truncate
BEFORE TRUNCATE ON audit_auditevent
FOR EACH STATEMENT EXECUTE FUNCTION audit_auditevent_refuse_change();
"""

DROP = "DROP TRIGGER audit_auditevent_refuse_truncate ON audit_auditevent;"


class Migration(migrations.Migration):
    dependencies = [("audit", "0002_append_only_trigger")]

    operations = [migrations.RunSQL(sql=CREATE, reverse_sql=DROP)]
