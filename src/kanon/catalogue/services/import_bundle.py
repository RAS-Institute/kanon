"""Import a catalogue bundle: its catalogue version and each national layer version in it.

The bundle is the record of origin; the rows written here are derived from it,
so importing the same bundle twice changes nothing. A draft is brought in line with a changed
bundle record by record, matched on key: a record keeps its row, and so its id, for as long as
its key exists. That is what lets a validation decision on unchanged text stay effective; a
decision on text that changed no longer matches the record's content hash and so no longer
applies, but stays in the table as history.

A key keeps its locator in every version of its framework: a bundle that moves one is refused whole,
before anything is written.
"""

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from django.db import models, transaction

from kanon.accounts.models import User
from kanon.accounts.permissions import is_active_staff
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.errors import (
    BundleRejectedError,
    PublishedVersionReusedError,
    StaffRequiredError,
)
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    Source,
    VersionState,
    VersionUpload,
)
from kanon_catalogue import schema
from kanon_catalogue.bundle import unpack
from kanon_catalogue.errors import ArchiveRefusedError, BundleInvalid, Problem
from kanon_catalogue.hashing import bundle_hash, content_hash, layer_hashes
from kanon_catalogue.loader import Bundle, Located, NationalLayer, Record, RecordKind, load_files
from kanon_catalogue.verify import verify_quotes
from kanon_catalogue.wire import Outcome


@dataclass(frozen=True)
class LayerImport:
    layer_version: NationalLayerVersion
    outcome: Outcome


@dataclass(frozen=True)
class ImportResult:
    catalogue_version: CatalogueVersion
    outcome: Outcome
    layers: tuple[LayerImport, ...]


def import_bundle(bundle: Bundle, uploaded_by: User) -> ImportResult:
    """Store the bundle's catalogue version and its national layer versions, in one transaction.

    A version already stored with the same hash is left as it is. A draft with a different
    hash is replaced. A published or withdrawn version with a different hash is refused
    (`PublishedVersionReusedError`), and so is the whole import with it.
    """
    _require_staff(uploaded_by)
    checked = _checked(bundle)
    with transaction.atomic():
        return _Import(checked, uploaded_by).run()


def import_archive(archive: bytes, uploaded_by: User) -> ImportResult:
    """Unpack an uploaded bundle archive and import it (`import_bundle`).

    The uploader's right is checked before a byte of the archive is read. An archive that
    cannot be unpacked safely, or whose files break the format, is refused with every problem
    found, in the same error as a bundle whose quotations do not hold.
    """
    _require_staff(uploaded_by)
    try:
        bundle = unpack(archive)
    except ArchiveRefusedError as error:
        raise BundleRejectedError([Problem("", "", str(error))]) from error
    except BundleInvalid as error:
        raise BundleRejectedError(error.problems) from error
    return import_bundle(bundle, uploaded_by)


def _require_staff(user: User) -> None:
    if not is_active_staff(user):
        raise StaffRequiredError


def _checked(bundle: Bundle) -> Bundle:
    """The bundle read again from its files and its quotations verified, on the server.

    The client's check is never trusted, and neither is the `Bundle` object: everything the
    import stores is read here from the bundle's files.
    """
    try:
        checked = load_files(bundle.files)
    except BundleInvalid as error:
        raise BundleRejectedError(error.problems) from error
    if problems := verify_quotes(checked):
        raise BundleRejectedError(problems)
    return checked


class _Import:
    def __init__(self, bundle: Bundle, uploaded_by: User) -> None:
        self.bundle = bundle
        self.uploaded_by = uploaded_by
        self.hashes = {
            (record.kind, record.key): content_hash(record) for record in bundle.records()
        }
        self.catalogue_source_keys = {
            record.key for record in bundle.catalogue_records() if record.kind is RecordKind.SOURCE
        }

    def run(self) -> ImportResult:
        if problems := sorted(set(_moved_locators(self.bundle))):
            raise BundleRejectedError(problems)
        catalogue = self.bundle.catalogue
        version = (
            CatalogueVersion.objects.select_for_update()
            .filter(framework=catalogue.framework, version=catalogue.version)
            .first()
        )
        outcome = _outcome(version, bundle_hash(self.bundle))
        if version is None:
            version = CatalogueVersion.objects.create(
                framework=catalogue.framework,
                version=catalogue.version,
                bundle_hash=bundle_hash(self.bundle),
                uploaded_by=self.uploaded_by,
                **_catalogue_file_fields(catalogue),
            )
        stale: list[models.QuerySet[Any]] = []
        if outcome is not Outcome.UNCHANGED:
            stale = self._write_catalogue(version, outcome)
        layers = tuple(self._import_layer(version, layer) for layer in self.bundle.layers)
        # Removed last: a provision of a layer replaced above may have pointed at them.
        for queryset in stale:
            queryset.delete()
        return ImportResult(version, outcome, layers)

    def _write_catalogue(
        self, version: CatalogueVersion, outcome: Outcome
    ) -> list[models.QuerySet[Any]]:
        """Bring the draft in line with the bundle; return what is left to remove."""
        if outcome is Outcome.REPLACED:
            fields = {
                "bundle_hash": bundle_hash(self.bundle),
                "uploaded_by": self.uploaded_by,
                **_catalogue_file_fields(self.bundle.catalogue),
            }
            for name, value in fields.items():
                setattr(version, name, value)
            version.save(update_fields=tuple(fields))
            self._remove_layers_not_in_bundle(version)
        VersionUpload.objects.create(
            catalogue_version=version,
            uploaded_by=self.uploaded_by,
            bundle_hash=version.bundle_hash,
        )
        sources = self._write_sources(self.catalogue_source_keys, catalogue_version=version)
        requirement_keys = [located.record.key for located in self.bundle.requirements]
        for position, located in enumerate(self.bundle.requirements):
            self._write_requirement(version, position, located, sources)
        action = {
            Outcome.CREATED: actions.CATALOGUE_VERSION_IMPORTED,
            Outcome.REPLACED: actions.CATALOGUE_VERSION_REPLACED,
        }[outcome]
        data = {
            "framework": version.framework,
            "version": version.version,
            "hash": version.bundle_hash,
        }
        audit.record(self.uploaded_by, action, version, data, None)
        return [
            Requirement.objects.filter(catalogue_version=version).exclude(key__in=requirement_keys),
            Source.objects.filter(catalogue_version=version).exclude(
                key__in=self.catalogue_source_keys
            ),
        ]

    def _remove_layers_not_in_bundle(self, version: CatalogueVersion) -> None:
        """A layer's hash binds its catalogue's hash, so a layer version built on the replaced
        draft no longer holds. Layers on a draft are drafts too (`services.publish`)."""
        in_bundle = {
            (layer.layer.member_state, layer.layer.version) for layer in self.bundle.layers
        }
        for layer_version in NationalLayerVersion.objects.filter(catalogue_version=version):
            if (layer_version.member_state, layer_version.version) not in in_bundle:
                data = {
                    "member_state": layer_version.member_state,
                    "version": layer_version.version,
                    "hash": layer_version.bundle_hash,
                }
                action = actions.NATIONAL_LAYER_VERSION_REMOVED
                audit.record(self.uploaded_by, action, layer_version, data, None)
                layer_version.delete()

    def _write_requirement(
        self,
        version: CatalogueVersion,
        position: int,
        located: Located[schema.Requirement],
        sources: Mapping[str, Source],
    ) -> None:
        record = located.record
        requirement, _ = Requirement.objects.update_or_create(
            catalogue_version=version,
            key=record.key,
            defaults={
                "locator": record.locator,
                "title": record.title,
                **_quotation_fields(record.text, sources),
                "content_hash": self.hashes[(RecordKind.REQUIREMENT, record.key)],
                "position": position,
            },
        )
        for example_position, example in enumerate(record.evidence_examples):
            EvidenceExample.objects.update_or_create(
                requirement=requirement,
                key=example.key,
                defaults={
                    **_quotation_fields(example.text, sources),
                    "guidance_section": example.guidance_section,
                    "applicability": example.applicability,
                    "content_hash": self.hashes[(RecordKind.EVIDENCE_EXAMPLE, example.key)],
                    "position": example_position,
                },
            )
        keys = [example.key for example in record.evidence_examples]
        EvidenceExample.objects.filter(requirement=requirement).exclude(key__in=keys).delete()

    def _import_layer(self, version: CatalogueVersion, layer: NationalLayer) -> LayerImport:
        member_state, label = layer.layer.member_state, layer.layer.version
        layer_hash = layer_hashes(self.bundle)[member_state]
        layer_version = (
            NationalLayerVersion.objects.select_for_update()
            .filter(catalogue_version=version, member_state=member_state, version=label)
            .first()
        )
        outcome = _outcome(layer_version, layer_hash)
        if outcome is Outcome.UNCHANGED and layer_version is not None:
            return LayerImport(layer_version, outcome)
        if layer_version is None:
            layer_version = NationalLayerVersion(
                catalogue_version=version, member_state=member_state, version=label
            )
        layer_version.bundle_hash = layer_hash
        layer_version.uploaded_by = self.uploaded_by
        layer_version.save()
        VersionUpload.objects.create(
            layer_version=layer_version,
            layer_framework=version.framework,
            layer_member_state=member_state,
            layer_label=label,
            uploaded_by=self.uploaded_by,
            bundle_hash=layer_hash,
        )
        self._write_provisions(version, layer_version, layer)
        action = {
            Outcome.CREATED: actions.NATIONAL_LAYER_VERSION_IMPORTED,
            Outcome.REPLACED: actions.NATIONAL_LAYER_VERSION_REPLACED,
        }[outcome]
        data = {"member_state": member_state, "version": label, "hash": layer_hash}
        audit.record(self.uploaded_by, action, layer_version, data, None)
        return LayerImport(layer_version, outcome)

    def _write_provisions(
        self, version: CatalogueVersion, layer_version: NationalLayerVersion, layer: NationalLayer
    ) -> None:
        own_source_keys = layer.source_keys() - self.catalogue_source_keys
        sources = {
            **{source.key: source for source in Source.objects.filter(catalogue_version=version)},
            **self._write_sources(own_source_keys, layer_version=layer_version),
        }
        requirements = dict(
            Requirement.objects.filter(catalogue_version=version).values_list("key", "pk")
        )
        keys = []
        for located in layer.provisions:
            requirement_id = requirements[located.record.requirement]
            for position, provision in enumerate(located.record.provisions):
                keys.append(provision.key)
                NationalProvision.objects.update_or_create(
                    layer_version=layer_version,
                    key=provision.key,
                    defaults={
                        "requirement_id": requirement_id,
                        "position": position,
                        **_provision_fields(provision, sources),
                        "content_hash": self.hashes[(RecordKind.NATIONAL_PROVISION, provision.key)],
                    },
                )
        NationalProvision.objects.filter(layer_version=layer_version).exclude(key__in=keys).delete()
        layer_version.sources.exclude(key__in=own_source_keys).delete()

    def _write_sources(
        self,
        keys: set[str],
        *,
        catalogue_version: CatalogueVersion | None = None,
        layer_version: NationalLayerVersion | None = None,
    ) -> dict[str, Source]:
        """Create or update the sources with these keys of one version, the catalogue version's or
        the layer version's; return them by key."""
        written = {}
        for located in self.bundle.sources:
            source = located.record
            if source.key in keys:
                written[source.key], _ = Source.objects.update_or_create(
                    catalogue_version=catalogue_version,
                    layer_version=layer_version,
                    key=source.key,
                    defaults={
                        **_source_fields(source),
                        "snapshot_text": self.bundle.snapshot(source.key).decode("utf-8"),
                        "content_hash": self.hashes[(RecordKind.SOURCE, source.key)],
                    },
                )
        return written


def _outcome(existing: CatalogueVersion | NationalLayerVersion | None, new_hash: str) -> Outcome:
    if existing is None:
        return Outcome.CREATED
    if existing.bundle_hash == new_hash:
        return Outcome.UNCHANGED
    if existing.state != VersionState.DRAFT:
        raise PublishedVersionReusedError(str(existing))
    return Outcome.REPLACED


def _catalogue_file_fields(catalogue: schema.CatalogueFile) -> dict[str, str]:
    return {
        "title": catalogue.title,
        "base_act": catalogue.base_act,
        "applicability_note": catalogue.applicability_note or "",
    }


def _moved_locators(bundle: Bundle) -> Iterator[Problem]:
    """A problem for each requirement or provision key of the bundle that has another locator
    in a stored version of the same framework, this version's draft included.

    A provision found nowhere (`none_found`) has no locator; it is compared only once both
    sides have one, so a provision found after a `none_found` record is not a move.
    """
    framework = bundle.catalogue.framework
    by_kind: dict[RecordKind, dict[str, Record]] = {}
    for record in bundle.records():
        by_kind.setdefault(record.kind, {})[record.key] = record
    requirements = by_kind.get(RecordKind.REQUIREMENT, {})
    stored_requirements = Requirement.objects.filter(
        catalogue_version__framework=framework, key__in=list(requirements)
    ).values_list("key", "locator", "catalogue_version__version")
    for key, locator, version in stored_requirements:
        if (problem := _moved(requirements[key], locator, version)) is not None:
            yield problem
    provisions = by_kind.get(RecordKind.NATIONAL_PROVISION, {})
    stored_provisions = NationalProvision.objects.filter(
        layer_version__catalogue_version__framework=framework,
        key__in=list(provisions),
        locator__gt="",
    ).values_list("key", "locator", "layer_version__catalogue_version__version")
    for key, locator, version in stored_provisions:
        if (problem := _moved(provisions[key], locator, version)) is not None:
            yield problem


def _moved(record: Record, stored_locator: object, version: str) -> Problem | None:
    """The problem if the record's locator differs from the one stored in `version`."""
    locator = record.content.get("locator")
    if locator is None or locator == stored_locator:
        return None
    message = (
        f"the key {record.key!r} has the locator {_shown(stored_locator)} in version {version} "
        f"and {_shown(locator)} here; a key keeps its locator in every version, so a record at "
        "another locator needs a new key"
    )
    return Problem(record.file, f"{record.pointer}/locator", message)


def _shown(locator: object) -> str:
    return json.dumps(locator, sort_keys=True, ensure_ascii=False)


def _source_fields(source: schema.Source) -> dict[str, object]:
    return {
        "kind": source.kind,
        "title": source.title,
        "identifier": source.identifier,
        "url": source.url,
        "language": source.language,
        "fetched_at": source.fetched_at,
        "snapshot_sha256": source.snapshot_sha256,
        "licence": source.licence,
    }


def _quotation_fields(
    quotation: schema.Quotation, sources: Mapping[str, Source]
) -> dict[str, object]:
    return {
        "text": quotation.verbatim,
        "language": quotation.language,
        "source": sources[quotation.source],
        "source_locator": quotation.source_locator,
    }


def _provision_fields(
    provision: schema.NationalProvision, sources: Mapping[str, Source]
) -> dict[str, object]:
    """A `none_found` provision has no quotation: its text, language and source stay empty."""
    empty_quotation = {"text": "", "language": "", "source": None, "source_locator": ""}
    summary = provision.summary
    return {
        "relation": provision.relation,
        "locator": provision.locator or "",
        "note": provision.note or "",
        **(
            empty_quotation
            if provision.text is None
            else _quotation_fields(provision.text, sources)
        ),
        "summary": "" if summary is None else summary.text,
        "summary_language": "" if summary is None else summary.language,
        "summary_origin": "" if summary is None else summary.origin,
    }
