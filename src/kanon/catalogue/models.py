"""The requirement catalogue and its national layers, as imported from catalogue bundles.

The bundle files are the record of origin; these rows are what the server reads. Catalogue data is
shared by every organisation and carries no organisation (docs/ARCHITECTURE.md section 5).

Published versions are immutable (docs/ARCHITECTURE.md constraint 7): a report cites a version and
its hash, so the text behind them must never change. Two guards hold this. Each record model refuses
`save()` and `delete()` once its version is no longer a draft, so the mistake surfaces where it is
made; and migration 0002 installs PostgreSQL triggers that refuse the same `INSERT`, `UPDATE` and
`DELETE`, so a queryset `update()`, raw SQL or a shell session cannot get round the first. A draft
changes only by re-import (`services.import_bundle`).
"""

from typing import Any, ClassVar, override

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.accounts.append_only import AppendOnly
from kanon.catalogue.errors import PublishedRecordError
from kanon_catalogue import wire
from kanon_catalogue.schema import Applicability, Relation, SummaryOrigin


class VersionState(models.TextChoices):
    """Values from `kanon_catalogue.wire`, which the API's replies and the CLI share."""

    DRAFT = wire.VersionState.DRAFT.value, _("Draft")
    PUBLISHED = wire.VersionState.PUBLISHED.value, _("Published")
    WITHDRAWN = wire.VersionState.WITHDRAWN.value, _("Withdrawn")


class Verdict(models.TextChoices):
    ACCEPTED = "accepted", _("Accepted")
    REJECTED = "rejected", _("Rejected")


class ValidationState(models.TextChoices):
    """A record's state: the verdict of its latest decision bound to its current text and
    source. Values from `kanon_catalogue.wire`."""

    UNVALIDATED = wire.ValidationState.UNVALIDATED.value, _("Unvalidated")
    ACCEPTED = wire.ValidationState.ACCEPTED.value, _("Accepted")
    REJECTED = wire.ValidationState.REJECTED.value, _("Rejected")


class RecordType(models.TextChoices):
    """The records a validator signs off. Values match `kanon_catalogue.loader.RecordKind`."""

    REQUIREMENT = "requirement", _("Requirement")
    EVIDENCE_EXAMPLE = "evidence_example", _("Evidence example")
    NATIONAL_PROVISION = "national_provision", _("National provision")


def _choices(values: type[Applicability | Relation | SummaryOrigin]) -> list[tuple[str, str]]:
    """Django choices from an enumeration of the catalogue file format, which owns the values."""
    return [(member.value, member.value) for member in values]


def _published_has_publisher(prefix: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=~models.Q(state=VersionState.PUBLISHED)
        | models.Q(published_by__isnull=False, published_at__isnull=False),
        name=f"{prefix}_published_has_publisher",
    )


def _state_valid(prefix: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=models.Q(state__in=VersionState.values), name=f"{prefix}_state_valid"
    )


class CatalogueVersion(models.Model):
    """One version of a framework's catalogue: its requirements, evidence examples and sources.

    `bundle_hash` is `kanon_catalogue.hashing.bundle_hash` of the bundle it was imported from;
    it covers `title`, `base_act` and `applicability_note`, which come from `catalogue.yaml`.
    `uploaded_by` is the latest uploader; `uploads` holds every one (`VersionUpload`).
    """

    framework = models.CharField(_("framework"), max_length=100)
    version = models.CharField(_("version"), max_length=50)
    # Empty only for a version imported before these columns existed.
    title = models.TextField(_("title"), blank=True, default="")
    base_act = models.TextField(_("base act"), blank=True, default="")
    # Which entity types the evidence examples marked `as_published` apply to. Free text written
    # by the extraction, not quoted from a source; empty when the bundle gives none.
    applicability_note = models.TextField(_("applicability note"), blank=True, default="")
    bundle_hash = models.CharField(max_length=64)
    state = models.CharField(
        _("state"), max_length=20, choices=VersionState.choices, default=VersionState.DRAFT
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    published_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("framework", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("framework", "version"), name="catalogue_version_unique_version"
            ),
            _state_valid("catalogue_version"),
            _published_has_publisher("catalogue_version"),
        )

    def __str__(self) -> str:
        return f"{self.framework} {self.version}"


class NationalLayerVersion(models.Model):
    """One version of a Member State's layer over one catalogue version.

    `bundle_hash` is `kanon_catalogue.hashing.layer_hash`, which binds the catalogue's hash: the
    same provisions over a changed catalogue are a different layer.

    At most one layer of a Member State is published on a catalogue version, so "the layer of BG on
    nis2 1.0" names one version and an assessment run's choice of layers is determined. Publishing a
    corrected layer withdraws the one published before it (`services.publish`); the partial unique
    index `catalogue_layer_one_published` holds the rule for every client of the database.
    """

    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.PROTECT, related_name="national_layers"
    )
    member_state = models.CharField(_("Member State"), max_length=2)
    version = models.CharField(_("version"), max_length=50)
    bundle_hash = models.CharField(max_length=64)
    state = models.CharField(
        _("state"), max_length=20, choices=VersionState.choices, default=VersionState.DRAFT
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    published_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("catalogue_version_id", "member_state", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("catalogue_version", "member_state", "version"),
                name="catalogue_layer_unique_version",
            ),
            models.UniqueConstraint(
                fields=("catalogue_version", "member_state"),
                condition=models.Q(state=VersionState.PUBLISHED),
                name="catalogue_layer_one_published",
            ),
            _state_valid("catalogue_layer"),
            _published_has_publisher("catalogue_layer"),
        )

    def __str__(self) -> str:
        return f"{self.member_state} {self.version} on {self.catalogue_version}"


class DraftOnlyRecord(models.Model):
    """A record that may be saved or deleted only while its version is a draft.

    The version's state is read from the database, not from a related object held in memory,
    which may be stale. The database triggers of migration 0002 enforce the same rule.
    """

    class Meta:
        abstract = True

    @override
    def save(self, *args: Any, **kwargs: Any) -> None:
        self._refuse_unless_draft()
        super().save(*args, **kwargs)

    @override
    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        self._refuse_unless_draft()
        return super().delete(*args, **kwargs)

    def version_state(self) -> str:
        raise NotImplementedError

    def _refuse_unless_draft(self) -> None:
        if self.version_state() != VersionState.DRAFT:
            raise PublishedRecordError(self._meta.label)


def _catalogue_state(version_id: int) -> str:
    return CatalogueVersion.objects.values_list("state", flat=True).get(pk=version_id)


def _layer_state(layer_version_id: int) -> str:
    return NationalLayerVersion.objects.values_list("state", flat=True).get(pk=layer_version_id)


class Source(DraftOnlyRecord):
    """A fetched source document that records quote.

    A source belongs either to a catalogue version or to one national layer version, never
    both: a source only national layers draw on is counted in those layers' hashes, not the
    catalogue's, so a new layer version can add a national act to a published
    catalogue version without touching it.
    """

    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.CASCADE, null=True, related_name="sources"
    )
    layer_version = models.ForeignKey(
        NationalLayerVersion, on_delete=models.CASCADE, null=True, related_name="sources"
    )
    key = models.CharField(max_length=200)
    kind = models.CharField(max_length=100)
    title = models.TextField()
    identifier = models.CharField(max_length=500)
    url = models.URLField(max_length=2000)
    language = models.CharField(max_length=2)
    fetched_at = models.DateField()
    snapshot_sha256 = models.CharField(max_length=64)
    # The fetched source as the bundle's snapshot holds it, so that a validator reads each
    # quotation in its context. Empty only for a source imported before the
    # column existed.
    snapshot_text = models.TextField(blank=True, default="")
    licence = models.TextField()
    # `kanon_catalogue.hashing.content_hash` of the source record: its title, identifier, URL,
    # fetch date and snapshot hash. A validation decision records it, so a changed source makes
    # the records that quote it unvalidated again. Empty only for
    # a source imported before the column existed.
    content_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ("key", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(catalogue_version__isnull=False, layer_version__isnull=True)
                | models.Q(catalogue_version__isnull=True, layer_version__isnull=False),
                name="catalogue_source_one_owner",
            ),
            models.UniqueConstraint(
                fields=("catalogue_version", "key"), name="catalogue_source_unique_in_catalogue"
            ),
            models.UniqueConstraint(
                fields=("layer_version", "key"), name="catalogue_source_unique_in_layer"
            ),
        )

    def __str__(self) -> str:
        return self.key

    @override
    def version_state(self) -> str:
        if self.catalogue_version_id is not None:
            return _catalogue_state(self.catalogue_version_id)
        if self.layer_version_id is not None:
            return _layer_state(self.layer_version_id)
        return VersionState.DRAFT  # no version yet: the database's owner constraint refuses it


class Requirement(DraftOnlyRecord):
    """One requirement of a framework, its text quoted verbatim from its source."""

    record_type: ClassVar[RecordType] = RecordType.REQUIREMENT

    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.CASCADE, related_name="requirements"
    )
    key = models.CharField(max_length=200)
    locator = models.JSONField()
    title = models.TextField()
    text = models.TextField()
    language = models.CharField(max_length=2)
    source = models.ForeignKey(Source, on_delete=models.RESTRICT, related_name="+")
    source_locator = models.CharField(max_length=500)
    content_hash = models.CharField(max_length=64)
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ("catalogue_version_id", "position", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("catalogue_version", "key"), name="catalogue_requirement_unique_key"
            ),
        )

    def __str__(self) -> str:
        return self.key

    @override
    def version_state(self) -> str:
        return _catalogue_state(self.catalogue_version_id)

    def owning_version(self) -> CatalogueVersion:
        """The version a validator signs this record off in."""
        return self.catalogue_version


class EvidenceExample(DraftOnlyRecord):
    """An example of evidence for a requirement, quoted verbatim from published guidance."""

    record_type: ClassVar[RecordType] = RecordType.EVIDENCE_EXAMPLE

    requirement = models.ForeignKey(
        Requirement, on_delete=models.CASCADE, related_name="evidence_examples"
    )
    key = models.CharField(max_length=200)
    text = models.TextField()
    language = models.CharField(max_length=2)
    source = models.ForeignKey(Source, on_delete=models.RESTRICT, related_name="+")
    source_locator = models.CharField(max_length=500)
    guidance_section = models.TextField()
    applicability = models.CharField(max_length=20, choices=_choices(Applicability))
    content_hash = models.CharField(max_length=64)
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ("requirement_id", "position", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("requirement", "key"), name="catalogue_evidence_example_unique_key"
            ),
            models.CheckConstraint(
                condition=models.Q(applicability__in=[member.value for member in Applicability]),
                name="catalogue_evidence_example_applicability_valid",
            ),
        )

    def __str__(self) -> str:
        return self.key

    @override
    def version_state(self) -> str:
        return (
            Requirement.objects.filter(pk=self.requirement_id)
            .values_list("catalogue_version__state", flat=True)
            .get()
        )

    def owning_version(self) -> CatalogueVersion:
        """The version a validator signs this record off in: its requirement's."""
        return self.requirement.catalogue_version


class NationalProvision(DraftOnlyRecord):
    """A provision of national law linked to the requirement it implements.

    `relation` `none_found` means the search found no implementing provision: the row then has
    no text and no source, and `note` says where the search was made. `summary` is not legal
    text and is never used for matching; `summary_origin` says who wrote it.
    """

    record_type: ClassVar[RecordType] = RecordType.NATIONAL_PROVISION

    layer_version = models.ForeignKey(
        NationalLayerVersion, on_delete=models.CASCADE, related_name="provisions"
    )
    requirement = models.ForeignKey(Requirement, on_delete=models.RESTRICT, related_name="+")
    key = models.CharField(max_length=200)
    relation = models.CharField(max_length=30, choices=_choices(Relation))
    locator = models.CharField(max_length=500, blank=True)
    text = models.TextField(blank=True)
    language = models.CharField(max_length=2, blank=True)
    source = models.ForeignKey(Source, on_delete=models.RESTRICT, null=True, related_name="+")
    source_locator = models.CharField(max_length=500, blank=True)
    summary = models.TextField(blank=True)
    summary_language = models.CharField(max_length=2, blank=True)
    summary_origin = models.CharField(max_length=10, choices=_choices(SummaryOrigin), blank=True)
    note = models.TextField(blank=True)
    content_hash = models.CharField(max_length=64)
    position = models.PositiveIntegerField()

    class Meta:
        # By the requirement's position, which the bundle hash covers, not by its row id, which
        # depends on what the server imported before.
        ordering = ("layer_version_id", "requirement__position", "position", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("layer_version", "key"), name="catalogue_provision_unique_key"
            ),
            models.CheckConstraint(
                condition=models.Q(relation__in=[member.value for member in Relation]),
                name="catalogue_provision_relation_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(relation=Relation.NONE_FOUND.value, text="", source__isnull=True)
                | (
                    ~models.Q(relation=Relation.NONE_FOUND.value)
                    & ~models.Q(text="")
                    & models.Q(source__isnull=False)
                ),
                name="catalogue_provision_text_matches_relation",
            ),
            models.CheckConstraint(
                condition=~models.Q(relation=Relation.NONE_FOUND.value) | ~models.Q(note=""),
                name="catalogue_provision_none_found_has_note",
            ),
            models.CheckConstraint(
                condition=models.Q(summary_origin__in=["", *(m.value for m in SummaryOrigin)]),
                name="catalogue_provision_summary_origin_valid",
            ),
        )

    def __str__(self) -> str:
        return self.key

    @override
    def version_state(self) -> str:
        return _layer_state(self.layer_version_id)

    def owning_version(self) -> NationalLayerVersion:
        """The version a validator signs this record off in: its layer version."""
        return self.layer_version


class ValidationDecision(AppendOnly):
    """A validator's verdict on a record, bound to the content hash of the exact text it saw.

    Decisions are events (docs/ARCHITECTURE.md section 4): a new decision supersedes an older one,
    which stays as history. The model refuses to save an existing row or delete one, and migration
    0002 installs a trigger that refuses `UPDATE` and `DELETE` in the database. `record_id` is not a
    foreign key: a decision outlives the draft record it was about, as history.
    """

    record_type = models.CharField(max_length=30, choices=RecordType.choices)
    record_id = models.PositiveBigIntegerField()
    content_hash = models.CharField(max_length=64)
    # The content hash of the record's source as the validator read it (`Source.content_hash`);
    # empty for a record that quotes nothing. A decision applies while both hashes hold.
    source_hash = models.CharField(max_length=64, blank=True, default="")
    verdict = models.CharField(max_length=10, choices=Verdict.choices)
    note = models.TextField(blank=True)
    validator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("id",)
        indexes = (models.Index(fields=("record_type", "record_id"), name="catalogue_vd_record"),)
        constraints = (
            models.CheckConstraint(
                condition=models.Q(record_type__in=RecordType.values),
                name="catalogue_vd_record_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(verdict__in=Verdict.values), name="catalogue_vd_verdict_valid"
            ),
        )

    def __str__(self) -> str:
        return f"{self.verdict} {self.record_type}:{self.record_id}"


class VersionUpload(AppendOnly):
    """One upload that created or replaced a draft version: who uploaded which bundle hash.

    Every uploader of a version is barred from validating its records: a second person's replacement
    of the draft does not make the first person's text theirs to sign off. `uploaded_by` on the
    version holds only the latest uploader, so the set is kept here, one row per upload. An upload
    that left the version unchanged writes nothing and so adds no row.

    An upload of a national layer names the layer by framework, Member State and version, and the
    bar follows those three: a draft layer that is removed and
    pushed again is a new `NationalLayerVersion` row, but the same layer. So these rows outlive the
    layer version they were written for. `layer_version` then points at no row, which is why the
    database holds no foreign key for it; clearing it would be an update.

    Rows are never updated, and only those of a catalogue version are ever deleted, with it:
    deleting rows would lift an uploader's bar. The model refuses to save an existing row or
    delete one; migration 0004 installs a trigger that refuses `UPDATE`, and migrations 0005 and
    0006 one that refuses, at commit, the `DELETE` of a layer's row or of a row whose catalogue
    version still exists. The check waits for the commit because Django deletes a version's
    uploads before the version itself.
    """

    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.CASCADE, null=True, related_name="uploads"
    )
    layer_version = models.ForeignKey(
        NationalLayerVersion,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        null=True,
        related_name="uploads",
    )
    # The layer's identity; empty for an upload of a catalogue version.
    layer_framework = models.CharField(max_length=100, blank=True, default="")
    layer_member_state = models.CharField(max_length=2, blank=True, default="")
    layer_label = models.CharField(max_length=50, blank=True, default="")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    bundle_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("id",)
        constraints = (
            models.CheckConstraint(
                condition=models.Q(catalogue_version__isnull=False, layer_version__isnull=True)
                | models.Q(catalogue_version__isnull=True, layer_version__isnull=False),
                name="catalogue_upload_one_version",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    layer_version__isnull=True,
                    layer_framework="",
                    layer_member_state="",
                    layer_label="",
                )
                | (
                    models.Q(layer_version__isnull=False)
                    & ~models.Q(layer_framework="")
                    & ~models.Q(layer_member_state="")
                    & ~models.Q(layer_label="")
                ),
                name="catalogue_upload_names_its_layer",
            ),
        )

    def __str__(self) -> str:
        return f"upload {self.bundle_hash[:12]} by {self.uploaded_by_id}"
