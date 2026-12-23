"""The abstract base of every organisation-owned model (docs/ARCHITECTURE.md section 5)."""

from typing import Any, NoReturn, Self, TypeVar, override

from django.db import migrations, models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.utils import truncate_name
from django.db.models.sql import Query
from django.db.models.sql.compiler import SQLCompiler

from kanon.accounts.errors import (
    MissingOrganisationError,
    OrganisationChangeError,
    UnscopedQueryError,
)
from kanon.accounts.models import Organisation

_Scoped = TypeVar("_Scoped", bound=models.Model)

# PostgreSQL truncates identifiers longer than this, so longer constraint names are shortened
# with a hash, as Django does for its own.
_MAX_IDENTIFIER_LENGTH = 63


class _OrganisationGuardedQuery(Query):
    """A query that refuses to compile to SQL until it is resolved to one organisation.

    The guard sits here rather than on the queryset's evaluation methods because every way of
    running a query (iteration, `get`, `count`, `exists`, `aggregate`, `values`, `explain`, use
    as a subquery) compiles it, so one check covers them all, including ones added later.
    `Query.clone` copies the instance dictionary, so the resolved organisation follows every
    chained queryset.

    The query records *which* organisation it is resolved to, not only that it is: a combined
    query (`union`, `intersection`, `difference`) and the operators `|`, `&` and `^` merge
    another query's WHERE clause without checking it, so they are refused unless every part is
    resolved to the same organisation.
    """

    resolved_organisation_id: int | None = None

    @override
    def get_compiler(
        self,
        using: str | None = None,
        connection: BaseDatabaseWrapper | None = None,
        elide_empty: bool = True,
    ) -> SQLCompiler:
        _require_one_organisation(self, *self.combined_queries)
        compiler: SQLCompiler = super().get_compiler(using, connection, elide_empty)
        return compiler


def _require_one_organisation(query: Query, *others: Query) -> None:
    """Raise unless every query is guarded and resolved to the same organisation."""
    resolved = {
        each.resolved_organisation_id if isinstance(each, _OrganisationGuardedQuery) else None
        for each in (query, *others)
    }
    if None in resolved or len(resolved) > 1:
        raise UnscopedQueryError(query.model._meta.label if query.model else "?")


class OrganisationScopedQuerySet(models.QuerySet[_Scoped]):
    @override
    def __init__(
        self,
        model: type[_Scoped] | None = None,
        query: Query | None = None,
        using: str | None = None,
        hints: dict[str, models.Model] | None = None,
    ) -> None:
        super().__init__(model, query or _OrganisationGuardedQuery(model), using, hints)

    def for_organisation(self, organisation: Organisation) -> Self:
        return self.for_organisation_id(organisation.pk)

    def for_organisation_id(self, organisation_id: int) -> Self:
        """`for_organisation` for a caller that holds only the organisation's id: a job, which is
        handed ids and resolves them again (docs/ARCHITECTURE.md section 5). An id that names no
        organisation finds no row, as another organisation's row is not found."""
        scoped = self.filter(organisation_id=organisation_id)
        query = scoped.query
        if isinstance(query, _OrganisationGuardedQuery):
            query.resolved_organisation_id = organisation_id
        return scoped

    # The operators are checked on the queryset, not in `Query.combine`: when the left operand
    # is sliced, Django rebuilds it on the base manager, whose plain query would combine the
    # right operand's WHERE clause unchecked.

    def __and__(self, other: models.QuerySet[_Scoped]) -> Self:
        _require_one_organisation(self.query, other.query)
        return super().__and__(other)

    def __or__(self, other: models.QuerySet[_Scoped]) -> Self:
        _require_one_organisation(self.query, other.query)
        return super().__or__(other)

    def __xor__(self, other: models.QuerySet[_Scoped]) -> Self:
        _require_one_organisation(self.query, other.query)
        combined: Self = super().__xor__(other)  # type: ignore[misc]  # not in django-stubs 5.2
        return combined

    def raw(self, *_args: Any, **_kwargs: Any) -> NoReturn:
        """Refused: raw SQL ignores the queryset's filters. Use `all_organisations.raw(...)`
        or `connection.cursor()`, with the organisation filter written into the SQL."""
        raise UnscopedQueryError(self.model._meta.label)

    # `update` and `delete` can swap the query's class for Django's UpdateQuery or DeleteQuery
    # before compiling, which sidesteps the compiler guard; they check the query here instead.

    def update(self, **kwargs: Any) -> int:
        _require_one_organisation(self.query)
        # `bulk_update` reaches here too, with the attribute name `organisation_id`.
        if {"organisation", "organisation_id"} & kwargs.keys():
            raise OrganisationChangeError(self.model._meta.label)
        return super().update(**kwargs)

    def delete(self) -> tuple[int, dict[str, int]]:
        _require_one_organisation(self.query)
        return super().delete()


# Named like the variable, so that mypy's Django plugin finds the class by its run-time name and
# can type the default and reverse managers of each scoped model (`document.passages`).
OrganisationScopedManager = models.Manager.from_queryset(
    OrganisationScopedQuerySet, "OrganisationScopedManager"
)


class OrganisationScoped(models.Model):
    """A row that belongs to exactly one organisation.

    Why the default manager fails closed: the defect this guards against is a query that forgets
    its organisation filter and so shows one organisation's documents to another. A manager that
    returned every row by default would let that defect pass every test written by someone who
    only ever creates one organisation. So `Model.objects` refuses to run any query until
    `.for_organisation(organisation)` has been applied, and reading across organisations needs
    the separately named `Model.all_organisations`, which stands out in a diff and in review.

    Django's own machinery (forward foreign-key access, cascade deletion, `Model.save`) uses the
    base manager, which is a plain manager, so it is unaffected. These are refused, and have a
    scoped spelling:

    - a reverse related manager is built from the default manager, so `parent.children.all()`
      refuses even when the parent was fetched scoped: write
      `parent.children.for_organisation(organisation)`;
    - `prefetch_related("children")` refuses for the same reason: pass it
      `Prefetch("children", queryset=Child.objects.for_organisation(organisation))`;
    - uniqueness validation in `full_clean` uses the default manager: validate such rows in the
      service with a scoped query, or rely on the database constraint;
    - `raw()` ignores every filter, so it is refused outright: raw SQL goes through
      `all_organisations.raw(...)` or `connection.cursor()`, where review can see it;
    - combining querysets (`|`, `&`, `^`, `union`, `intersection`, `difference`) is refused
      unless every part is scoped to the same organisation.

    Reaching for `all_organisations` to silence one of these refusals reads every
    organisation's rows; use the scoped spelling.

    A scoped row never points at another organisation's row. Forward access and joins use the
    base manager, so a reply in one organisation pointing at a note of another would read that
    note through a correctly scoped query. The database refuses such a row: every foreign key
    from a scoped model to another scoped model is backed by a composite foreign key on
    (`organisation_id`, `<field>_id`) referencing a unique (`organisation_id`, `id`) on the
    parent. Django has no composite foreign key, so the migration that creates the relation
    adds it, after the tables exist, as the `RunSQL` operation that

        same_organisation_foreign_key("<child table>", "<field>_id", "<parent table>")

    returns, with its SQL copied literally into the migration rather than the helper called
    there: a migration is fixed history, and a later edit of the helper would otherwise change
    what an old migration applies and what its reverse drops. Each such migration is
    listed in `tests/test_same_organisation_keys.py`, which pins its SQL to the helper's.

    It covers `save`, `bulk_create` and `update` alike, and also refuses moving a parent that
    has children to another organisation. A scoped `update()` that sets `organisation` is
    refused outright. `tests/test_same_organisation_keys.py` fails when a foreign key between
    scoped models has no such key in the database, so a migration that leaves the line out is
    found.
    """

    organisation_id: int | None
    organisation = models.ForeignKey(
        "accounts.Organisation", on_delete=models.PROTECT, related_name="+"
    )

    all_organisations = models.Manager()
    objects = OrganisationScopedManager()

    class Meta:
        abstract = True
        # Named, because Django would otherwise make the first-declared manager the default.
        default_manager_name = "objects"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.organisation_id is None:
            raise MissingOrganisationError(self._meta.label)
        super().save(*args, **kwargs)


def same_organisation_foreign_key(table: str, column: str, parent_table: str) -> migrations.RunSQL:
    """The migration operation that makes the database refuse a row of `table` whose foreign
    key `column` points at a row of `parent_table` in another organisation.

    Both tables must be organisation-scoped. The operation adds a unique (`organisation_id`,
    `id`) on the parent and a composite foreign key on (`organisation_id`, `column`) that
    references it; its reverse drops both. Each relation adds its own parent key, so that
    reversing one relation never drops a key another relation still needs: a parent with
    several scoped children carries one such index per child, a cost accepted for independent,
    reversible migrations.

    The foreign key is deferred to the end of the transaction, like the one Django creates for
    the column itself, so rows may be inserted in any order within one transaction. A null
    `column` is not checked. The arguments are identifiers written in a migration, never input.
    """
    parent_key = _constraint_name(table, column, "organisation_key")
    foreign_key = _constraint_name(table, column, "same_organisation")
    return migrations.RunSQL(
        sql=[
            f'ALTER TABLE "{parent_table}" ADD CONSTRAINT "{parent_key}" '
            'UNIQUE ("organisation_id", "id")',
            f'ALTER TABLE "{table}" ADD CONSTRAINT "{foreign_key}" '
            f'FOREIGN KEY ("organisation_id", "{column}") '
            f'REFERENCES "{parent_table}" ("organisation_id", "id") '
            "DEFERRABLE INITIALLY DEFERRED",
        ],
        reverse_sql=[
            f'ALTER TABLE "{table}" DROP CONSTRAINT "{foreign_key}"',
            f'ALTER TABLE "{parent_table}" DROP CONSTRAINT "{parent_key}"',
        ],
    )


def _constraint_name(table: str, column: str, suffix: str) -> str:
    name: str = truncate_name(f"{table}_{column}_{suffix}", _MAX_IDENTIFIER_LENGTH)
    return name
