"""The disclaimer every report carries (docs/ARCHITECTURE.md constraint 1). It is copied into each
snapshot, so a report keeps the wording it was issued with."""

from typing import Final

from django.utils.translation import gettext_lazy as _

DISCLAIMER: Final = _(
    "This report lists, for each requirement, the passages of the organisation's own documents "
    "that a person confirmed as evidence, and the examples of evidence for which no passage was "
    "confirmed. It covers only the documents, the catalogue version and the national layers named "
    "in it. It is not a statement of compliance, and it is not legal advice."
)
