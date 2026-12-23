"""A read-only view of the catalogue for staff.

Catalogue rows come from bundles (`services.import_bundle`), publication from
`services.publish` and validation decisions from the validation interface; none is added,
changed or deleted here. The database refuses changes to published versions as well.
"""

from django.contrib import admin

from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    Source,
    ValidationDecision,
)
from kanon.web.django_bases import ReadOnlyModelAdmin

for model in (
    CatalogueVersion,
    NationalLayerVersion,
    Source,
    Requirement,
    EvidenceExample,
    NationalProvision,
    ValidationDecision,
):
    admin.site.register(model, ReadOnlyModelAdmin)
