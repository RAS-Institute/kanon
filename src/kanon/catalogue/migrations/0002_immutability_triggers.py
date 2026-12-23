"""Make published versions immutable, and validation decisions append-only, in the database.

The refusal lives in PostgreSQL as well as in the models so that it holds for every client of the
database: a queryset `update()` or `delete()`, raw SQL and a shell session (docs/ARCHITECTURE.md
constraint 7). The models' guards report the same mistake earlier, with a clearer message.

- A record (source, requirement, evidence example, national provision) can be inserted,
  updated or deleted only while the version it belongs to is a draft. An update is checked
  against the version the row leaves and the one it joins.
- A version that is no longer a draft cannot be deleted, and the only change it accepts is
  its state moving from published to withdrawn.
- A validation decision is never updated or deleted.

TRUNCATE is not refused here, unlike the audit log: a test that commits its writes empties
every table with one TRUNCATE afterwards, and TRUNCATE needs the table owner's privileges,
which the triggers cannot withhold in any case (see `AuditEvent`).

Reversing the migration drops the triggers and their functions and nothing else.
"""

from django.db import migrations

# A NULL state means the version row is gone: Django deletes a draft version and its records in
# an order of its own choosing, and a version that is not a draft cannot be deleted at all. A
# row pointing at a version that never existed is refused by its foreign key instead.
CREATE = """
CREATE FUNCTION catalogue_refuse_unless_draft(version_state text, operation text, tbl text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF version_state <> 'draft' THEN
        RAISE EXCEPTION 'published catalogue versions are immutable: % of % is refused',
            operation, tbl;
    END IF;
END;
$$;

CREATE FUNCTION catalogue_catalogue_state(version_id bigint) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT state FROM catalogue_catalogueversion WHERE id = version_id;
$$;

CREATE FUNCTION catalogue_layer_state(layer_version_id bigint) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT state FROM catalogue_nationallayerversion WHERE id = layer_version_id;
$$;

CREATE FUNCTION catalogue_requirement_state(requirement_id bigint) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT v.state FROM catalogue_requirement r
    JOIN catalogue_catalogueversion v ON v.id = r.catalogue_version_id
    WHERE r.id = requirement_id;
$$;

CREATE FUNCTION catalogue_source_state(catalogue_version_id bigint, layer_version_id bigint)
RETURNS text LANGUAGE sql STABLE AS $$
    SELECT COALESCE(
        catalogue_catalogue_state(catalogue_version_id), catalogue_layer_state(layer_version_id)
    );
$$;

CREATE FUNCTION catalogue_requirement_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM catalogue_refuse_unless_draft(
            catalogue_catalogue_state(OLD.catalogue_version_id), TG_OP, TG_TABLE_NAME);
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    PERFORM catalogue_refuse_unless_draft(
        catalogue_catalogue_state(NEW.catalogue_version_id), TG_OP, TG_TABLE_NAME);
    RETURN NEW;
END;
$$;

CREATE FUNCTION catalogue_evidence_example_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM catalogue_refuse_unless_draft(
            catalogue_requirement_state(OLD.requirement_id), TG_OP, TG_TABLE_NAME);
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    PERFORM catalogue_refuse_unless_draft(
        catalogue_requirement_state(NEW.requirement_id), TG_OP, TG_TABLE_NAME);
    RETURN NEW;
END;
$$;

CREATE FUNCTION catalogue_provision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM catalogue_refuse_unless_draft(
            catalogue_layer_state(OLD.layer_version_id), TG_OP, TG_TABLE_NAME);
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    PERFORM catalogue_refuse_unless_draft(
        catalogue_layer_state(NEW.layer_version_id), TG_OP, TG_TABLE_NAME);
    RETURN NEW;
END;
$$;

CREATE FUNCTION catalogue_source_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM catalogue_refuse_unless_draft(
            catalogue_source_state(OLD.catalogue_version_id, OLD.layer_version_id),
            TG_OP, TG_TABLE_NAME);
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    PERFORM catalogue_refuse_unless_draft(
        catalogue_source_state(NEW.catalogue_version_id, NEW.layer_version_id),
        TG_OP, TG_TABLE_NAME);
    RETURN NEW;
END;
$$;

CREATE FUNCTION catalogue_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state = 'draft' THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.state = 'withdrawn'
            AND (to_jsonb(NEW) - 'state') = (to_jsonb(OLD) - 'state') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'published catalogue versions are immutable: % of % is refused',
        TG_OP, TG_TABLE_NAME;
END;
$$;

CREATE FUNCTION catalogue_validation_decision_refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'validation decisions are append-only: % of % is refused',
        TG_OP, TG_TABLE_NAME;
END;
$$;

CREATE TRIGGER catalogue_requirement_draft_only
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_requirement
FOR EACH ROW EXECUTE FUNCTION catalogue_requirement_guard();

CREATE TRIGGER catalogue_evidence_example_draft_only
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_evidenceexample
FOR EACH ROW EXECUTE FUNCTION catalogue_evidence_example_guard();

CREATE TRIGGER catalogue_provision_draft_only
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_nationalprovision
FOR EACH ROW EXECUTE FUNCTION catalogue_provision_guard();

CREATE TRIGGER catalogue_source_draft_only
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_source
FOR EACH ROW EXECUTE FUNCTION catalogue_source_guard();

CREATE TRIGGER catalogue_catalogueversion_immutable
BEFORE UPDATE OR DELETE ON catalogue_catalogueversion
FOR EACH ROW EXECUTE FUNCTION catalogue_version_guard();

CREATE TRIGGER catalogue_nationallayerversion_immutable
BEFORE UPDATE OR DELETE ON catalogue_nationallayerversion
FOR EACH ROW EXECUTE FUNCTION catalogue_version_guard();

CREATE TRIGGER catalogue_validationdecision_append_only
BEFORE UPDATE OR DELETE ON catalogue_validationdecision
FOR EACH ROW EXECUTE FUNCTION catalogue_validation_decision_refuse_change();
"""

DROP = """
DROP TRIGGER catalogue_validationdecision_append_only ON catalogue_validationdecision;
DROP TRIGGER catalogue_nationallayerversion_immutable ON catalogue_nationallayerversion;
DROP TRIGGER catalogue_catalogueversion_immutable ON catalogue_catalogueversion;
DROP TRIGGER catalogue_source_draft_only ON catalogue_source;
DROP TRIGGER catalogue_provision_draft_only ON catalogue_nationalprovision;
DROP TRIGGER catalogue_evidence_example_draft_only ON catalogue_evidenceexample;
DROP TRIGGER catalogue_requirement_draft_only ON catalogue_requirement;
DROP FUNCTION catalogue_validation_decision_refuse_change();
DROP FUNCTION catalogue_version_guard();
DROP FUNCTION catalogue_source_guard();
DROP FUNCTION catalogue_provision_guard();
DROP FUNCTION catalogue_evidence_example_guard();
DROP FUNCTION catalogue_requirement_guard();
DROP FUNCTION catalogue_source_state(bigint, bigint);
DROP FUNCTION catalogue_requirement_state(bigint);
DROP FUNCTION catalogue_layer_state(bigint);
DROP FUNCTION catalogue_catalogue_state(bigint);
DROP FUNCTION catalogue_refuse_unless_draft(text, text, text);
"""


class Migration(migrations.Migration):
    dependencies = [("catalogue", "0001_initial")]

    operations = [migrations.RunSQL(sql=CREATE, reverse_sql=DROP)]
