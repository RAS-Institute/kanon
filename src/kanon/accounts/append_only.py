"""The model guard of rows that are added and never changed: decisions, uploads and issued reports.
It sits in `accounts`, beside `OrganisationScoped`, because every app that owns such rows may import
it."""

from typing import Any, override

from django.db import models

from kanon.accounts.errors import AppendOnlyError


class AppendOnly(models.Model):
    """A row that is added once: saving it again or deleting it through the model is refused.

    This is the readable refusal for Kanon's own code. A queryset's `update()` and `delete()`,
    and the cascade from a row it belongs to, do not come through here: each such table has
    triggers in its migrations, whose rules differ and are stated on the model.

    An organisation's model lists `OrganisationScoped` first. Django takes the default manager
    from the first base that is a model, and this one would give it a manager that reads every
    organisation's rows.
    """

    class Meta:
        abstract = True

    @override
    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise AppendOnlyError(self._meta.label)
        super().save(*args, **kwargs)

    @override
    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise AppendOnlyError(self._meta.label)
