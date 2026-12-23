"""Catalogue routes of the JSON API: upload a bundle, read versions and their validation state.

There is no route that validates or publishes. A record is signed off by a person in the validation
interface, never by the token that uploaded it (docs/ARCHITECTURE.md section 10): a token can only
add a draft, which counts for nothing until a validator has read it.
"""

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from ninja import Router, Status

from kanon.accounts.models import User
from kanon.accounts.permissions import Scope, is_active_staff
from kanon.api.auth import require_scope
from kanon.api.errors import ApiError
from kanon.catalogue.errors import (
    BundleRejectedError,
    PublishedVersionReusedError,
    StaffRequiredError,
)
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion
from kanon.catalogue.selectors import (
    RecordValidation,
    latest_decisions,
    validated_records,
    version_summary,
    visible_layers,
    visible_versions,
)
from kanon.catalogue.services.import_bundle import import_archive
from kanon_catalogue import wire
from kanon_catalogue.errors import Problem, QuoteProblem
from kanon_catalogue.loader import RecordKind
from kanon_catalogue.wire import BUNDLE_MEDIA_TYPE, Outcome

# The packed bundle, compressed. Its decompressed size has a limit of its own
# (`kanon_catalogue.bundle.DEFAULT_LIMITS`); this one bounds what the server reads at all.
MAX_BUNDLE_BYTES = 16 * 1024 * 1024

router = Router(tags=["catalogue"])


class BundleProblemsError(ApiError):
    """The uploaded bundle was refused for its content; the body lists every problem."""

    def __init__(self, error: BundleRejectedError) -> None:
        super().__init__(422, "bundle_invalid", str(error))
        self.problems = [_problem(problem) for problem in error.problems]

    def body(self) -> dict[str, dict[str, object]]:
        """Built from the wire model the CLI parses the reply with, so the two cannot differ."""
        detail = wire.ErrorDetail(code=self.code, message=self.message, problems=self.problems)
        return wire.ErrorReply(error=detail).model_dump()


@router.post(
    "/bundles",
    response={200: wire.BundleImport, 201: wire.BundleImport},
    summary="Upload a packed catalogue bundle; it is stored as a draft",
)
def upload_bundle(request: HttpRequest) -> Status[wire.BundleImport]:
    identity = require_scope(request, Scope.CATALOGUE_WRITE)
    archive = _read_bundle(request)
    try:
        result = import_archive(archive, identity.user)
    except BundleRejectedError as error:
        raise BundleProblemsError(error) from error
    except PublishedVersionReusedError as error:
        raise ApiError(409, "version_published", str(error)) from error
    except StaffRequiredError as error:
        raise ApiError(403, "staff_required", str(error)) from error
    catalogue_version = result.catalogue_version
    reply = wire.BundleImport(
        **_version_fields(catalogue_version).model_dump(),
        framework=catalogue_version.framework,
        outcome=result.outcome,
        national_layers=[
            wire.LayerImport(**_layer(layer.layer_version).model_dump(), outcome=layer.outcome)
            for layer in result.layers
        ],
    )
    status = 201 if result.outcome is Outcome.CREATED else 200
    return Status(status, reply)


@router.get("/versions", response=list[wire.CatalogueVersion], summary="Catalogue versions")
def list_versions(request: HttpRequest) -> list[wire.CatalogueVersion]:
    identity = require_scope(request, Scope.CATALOGUE_READ)
    return [_version(version, identity.user) for version in visible_versions(identity.user)]


@router.get(
    "/versions/{framework}/{version}",
    response=wire.CatalogueVersion,
    summary="One catalogue version and its national layers",
)
def get_version(request: HttpRequest, framework: str, version: str) -> wire.CatalogueVersion:
    identity = require_scope(request, Scope.CATALOGUE_READ)
    found = get_object_or_404(visible_versions(identity.user), framework=framework, version=version)
    return _version(found, identity.user)


@router.get(
    "/versions/{framework}/{version}/validation",
    response=wire.CatalogueValidation,
    summary="The validation state of every record of a version and of its national layers",
)
def get_validation(request: HttpRequest, framework: str, version: str) -> wire.CatalogueValidation:
    identity = require_scope(request, Scope.CATALOGUE_READ)
    found = get_object_or_404(visible_versions(identity.user), framework=framework, version=version)
    return wire.CatalogueValidation(
        **_version_fields(found).model_dump(),
        framework=found.framework,
        records=_record_validations(found, identity.user),
        national_layers=[
            wire.LayerValidation(
                **_layer(layer).model_dump(), records=_record_validations(layer, identity.user)
            )
            for layer in visible_layers(found, identity.user)
        ],
    )


def _read_bundle(request: HttpRequest) -> bytes:
    """The request body, refused before it is read if it is not a bundle or is too large."""
    if request.content_type != BUNDLE_MEDIA_TYPE:
        message = _("Send the packed bundle as %(media_type)s.") % {"media_type": BUNDLE_MEDIA_TYPE}
        raise ApiError(415, "unsupported_media_type", message)
    too_large = ApiError(
        413,
        "bundle_too_large",
        _("A packed bundle may be at most %(limit)d bytes.") % {"limit": MAX_BUNDLE_BYTES},
    )
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BUNDLE_BYTES:
        raise too_large
    # Read from the stream, not `request.body`, so that this route's own limit applies rather
    # than DATA_UPLOAD_MAX_MEMORY_SIZE, which is sized for forms. One byte past the limit
    # tells an understated Content-Length from an exact one.
    archive = request.read(MAX_BUNDLE_BYTES + 1)
    if len(archive) > MAX_BUNDLE_BYTES:
        raise too_large
    return archive


def _version_fields(version: CatalogueVersion | NationalLayerVersion) -> wire.VersionFields:
    summary = version_summary(version)
    return wire.VersionFields(
        version=version.version,
        state=wire.VersionState(version.state),
        bundle_hash=version.bundle_hash,
        validation=wire.ValidationCounts(
            unvalidated=summary.unvalidated, accepted=summary.accepted, rejected=summary.rejected
        ),
    )


def _layer(layer: NationalLayerVersion) -> wire.LayerVersion:
    return wire.LayerVersion(**_version_fields(layer).model_dump(), member_state=layer.member_state)


def _version(version: CatalogueVersion, user: User) -> wire.CatalogueVersion:
    return wire.CatalogueVersion(
        **_version_fields(version).model_dump(),
        framework=version.framework,
        national_layers=[_layer(layer) for layer in visible_layers(version, user)],
    )


def _record_validations(
    version: CatalogueVersion | NationalLayerVersion, reader: User
) -> list[wire.RecordValidation]:
    return [
        _record_validation(item, _validator_shown(item, reader))
        for item in latest_decisions(validated_records(version))
    ]


def _validator_shown(validation: RecordValidation, reader: User) -> str | None:
    """The deciding validator's email address, for staff only. An address is personal data:
    staff run the catalogue workflow and see who decided; every other reader sees the state
    without the person, as the web's catalogue browser shows it."""
    if validation.decision is None or not is_active_staff(reader):
        return None
    return validation.decision.validator.email


def _record_validation(
    validation: RecordValidation, validator: str | None
) -> wire.RecordValidation:
    decision = validation.decision
    return wire.RecordValidation(
        record_type=RecordKind(validation.record.record_type),
        key=validation.record.key,
        content_hash=validation.record.content_hash,
        state=wire.ValidationState(validation.state),
        validator=validator,
        decided_at=None if decision is None else decision.created_at,
        note="" if decision is None else decision.note,
    )


def _problem(problem: Problem | QuoteProblem) -> wire.BundleProblem:
    key = problem.key if isinstance(problem, QuoteProblem) else None
    return wire.BundleProblem(
        file=problem.file, pointer=problem.pointer, message=problem.message, key=key
    )
