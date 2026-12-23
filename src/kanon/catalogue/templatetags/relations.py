"""How a national provision's relation to its requirement is written for a person. The one wording
of each relation: the catalogue's pages, the pages of a run and the gap report load it."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from django import template
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from kanon_catalogue.schema import Relation

RELATION_LABELS: Final[Mapping[Relation, Promise]] = MappingProxyType(
    {
        Relation.IMPLEMENTS: _("Implements"),
        Relation.IMPLEMENTS_PARTIALLY: _("Implements partially"),
        Relation.GOES_BEYOND: _("Goes beyond"),
        Relation.NONE_FOUND: _("None found"),
    }
)

register = template.Library()


@register.filter
def relation_label(relation: str) -> str:
    """The words for a relation, given as a provision's row or the report's snapshot holds it."""
    return str(RELATION_LABELS[Relation(relation)])
