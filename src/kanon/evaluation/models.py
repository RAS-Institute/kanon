"""Gold sets: what people, reading without seeing any ranking, marked as evidence.

Evaluation measures the ranking against these labels, so a label comes from a person only and
nothing suggests one. Each labeller's labels are separate rows. A gold
set is `open` while people label and is then frozen for good.

The database holds the freeze, in the triggers of this app's first migration: once a set is frozen,
no label, mark or document of it is added or removed, and the set itself does not change. The one
exception is a document that is deleted: it takes its labels and marks with it, from a frozen set
too (docs/ARCHITECTURE.md section 10).

An evaluation run ranks the documents of a frozen set as an assessment run would and keeps what
it measured. It proposes nothing and nobody reviews it.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.accounts.scoping import OrganisationScoped
from kanon.ai.identity import ModelNameSource
from kanon.catalogue.models import CatalogueVersion, Requirement
from kanon.documents.models import Document, Passage, PassageGeneration
from kanon.matching.models import EmbeddingSpace, RunState
from kanon_catalogue import wire


class GoldSetState(models.TextChoices):
    OPEN = "open", _("Open for labelling")
    FROZEN = "frozen", _("Frozen")


class GoldSet(OrganisationScoped):
    """The requirements of a catalogue version, and the documents people read for each of them.

    Its inputs are fixed when it is created; afterwards only its state changes, once, from
    `open` to `frozen`. `document_count` is how many documents it was created with: a document
    deleted since takes its row of `documents` with it, and this number is what is left to say
    so, as for an assessment run. `imported_by` is who imported its labels from a file, and None
    for a set labelled here; that account cannot be deleted, so the note on where the labels
    came from never loses its person.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(_("name"), max_length=200)
    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.PROTECT, related_name="+"
    )
    documents: "models.ManyToManyField[Document, GoldSetDocument]" = models.ManyToManyField(
        Document, through="GoldSetDocument", related_name="+"
    )
    document_count = models.PositiveIntegerField()
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    state = models.CharField(
        _("state"), max_length=20, choices=GoldSetState.choices, default=GoldSetState.OPEN
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(state__in=GoldSetState.values),
                name="evaluation_goldset_state_valid",
            ),
        )

    def __str__(self) -> str:
        return self.name

    @property
    def is_frozen(self) -> bool:
        return self.state == GoldSetState.FROZEN


class GoldSetDocument(OrganisationScoped):
    """A document of a gold set, and the passage generation its labellers read.

    The generation is the document's current one when the set is created, and stays: a later
    reading of the document by another chunker or parser adds passages nobody labelled, so a mark
    that says "read" would otherwise come to stand for passages its labeller never saw.
    """

    gold_set = models.ForeignKey(GoldSet, on_delete=models.CASCADE, related_name="+")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="+")
    chunker_version = models.CharField(max_length=20)
    parser_version = models.CharField(max_length=20)

    class Meta:
        ordering = ("gold_set_id", "document_id")
        constraints = (
            models.UniqueConstraint(
                fields=("gold_set", "document"), name="evaluation_goldsetdocument_unique_in_set"
            ),
        )

    def __str__(self) -> str:
        return f"document {self.document_id} of gold set {self.gold_set_id}"

    @property
    def generation(self) -> PassageGeneration:
        return PassageGeneration(self.chunker_version, self.parser_version)


class GoldLabel(OrganisationScoped):
    """One person marked the passage as evidence for the requirement. Withdrawing the label
    while the set is open deletes the row; the audit log keeps each saved state."""

    gold_set = models.ForeignKey(GoldSet, on_delete=models.CASCADE, related_name="+")
    requirement = models.ForeignKey(Requirement, on_delete=models.PROTECT, related_name="+")
    passage = models.ForeignKey(Passage, on_delete=models.CASCADE, related_name="+")
    labeller = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("gold_set_id", "requirement_id", "passage_id", "labeller_id")
        constraints = (
            models.UniqueConstraint(
                fields=("gold_set", "requirement", "passage", "labeller"),
                name="evaluation_goldlabel_unique_per_labeller",
            ),
        )

    def __str__(self) -> str:
        return f"passage {self.passage_id} for requirement {self.requirement_id}"


class GoldReading(OrganisationScoped):
    """One person has read the whole document for the requirement, so that "read, and nothing
    found" differs from "not read"."""

    gold_set = models.ForeignKey(GoldSet, on_delete=models.CASCADE, related_name="+")
    requirement = models.ForeignKey(Requirement, on_delete=models.PROTECT, related_name="+")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="+")
    labeller = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("gold_set_id", "requirement_id", "document_id", "labeller_id")
        constraints = (
            models.UniqueConstraint(
                fields=("gold_set", "requirement", "document", "labeller"),
                name="evaluation_goldreading_unique_per_labeller",
            ),
        )

    def __str__(self) -> str:
        return f"document {self.document_id} read for requirement {self.requirement_id}"


class EvaluationRun(OrganisationScoped):
    """One measurement of the ranking against a frozen gold set.

    The space and the parameters are fixed when it is created. The rest is stored with its
    metrics when its job ends: `floor_score`, the space's floor score the figures were computed
    under; the rerank model's name and how it is known, both None when nothing was reranked; and
    the Kanon version that ranked. With the gold set's catalogue version they are what produced
    the figures. `metrics` is a `wire.EvaluationMetrics`, set only when the run is `ready`, and
    `failure_reason` only when it is `failed`. A run that is ready never changes.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    gold_set = models.ForeignKey(GoldSet, on_delete=models.PROTECT, related_name="+")
    space = models.ForeignKey(EmbeddingSpace, on_delete=models.PROTECT, related_name="+")
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    parameters = models.JSONField()
    floor_score = models.FloatField(null=True, blank=True)
    rerank_model_name = models.CharField(  # noqa: DJ001 -- None means nothing was reranked, as for an assessment run
        max_length=200, null=True, blank=True
    )
    rerank_model_name_source = models.CharField(  # noqa: DJ001 -- None means nothing was reranked, as for the name
        max_length=30, null=True, blank=True
    )
    kanon_version = models.CharField(max_length=50, blank=True)
    metrics = models.JSONField(null=True, blank=True)
    state = models.CharField(
        _("state"), max_length=20, choices=RunState.choices, default=RunState.QUEUED
    )
    failure_reason = models.TextField(_("why the evaluation failed"), blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(state=RunState.READY, metrics__isnull=False, failure_reason="")
                | models.Q(state=RunState.FAILED, metrics__isnull=True, failure_reason__gt="")
                | models.Q(
                    state__in=[RunState.QUEUED, RunState.RUNNING],
                    metrics__isnull=True,
                    failure_reason="",
                ),
                name="evaluation_evaluationrun_state_with_its_result",
            ),
            models.CheckConstraint(
                condition=models.Q(rerank_model_name=None, rerank_model_name_source=None)
                | models.Q(
                    rerank_model_name__isnull=False,
                    rerank_model_name_source__in=[source.value for source in ModelNameSource],
                ),
                name="evaluation_evaluationrun_rerank_name_with_source",
            ),
        )

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M:%S}"

    @property
    def results(self) -> wire.EvaluationMetrics | None:
        """The figures; None until the run is ready."""
        return None if self.metrics is None else wire.EvaluationMetrics.model_validate(self.metrics)

    @property
    def rerank_name_declared(self) -> bool:
        return self.rerank_model_name_source == ModelNameSource.DECLARED_BY_OPERATOR
