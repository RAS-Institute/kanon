"""What the CLI tests need of a server: replies in the API's wire format, and a way to send the
CLI's requests to Kanon's own Django application instead of a network."""

import httpx
from django.test import Client

from kanon_catalogue import wire

SERVER = "https://kanon.test"
TOKEN = "kanon_test-token-that-must-never-be-printed"  # noqa: S105 -- test data, not a secret


def counts(unvalidated: int = 0, accepted: int = 0, rejected: int = 0) -> wire.ValidationCounts:
    return wire.ValidationCounts(unvalidated=unvalidated, accepted=accepted, rejected=rejected)


def import_reply(outcome: wire.Outcome = wire.Outcome.CREATED) -> wire.BundleImport:
    layer = wire.LayerImport(
        member_state="XX",
        version="0.1",
        state=wire.VersionState.DRAFT,
        bundle_hash="b" * 64,
        validation=counts(unvalidated=2),
        outcome=outcome,
    )
    return wire.BundleImport(
        framework="example",
        version="0.1",
        state=wire.VersionState.DRAFT,
        bundle_hash="a" * 64,
        validation=counts(unvalidated=3),
        outcome=outcome,
        national_layers=[layer],
    )


def error_reply(code: str, message: str, problems: list[wire.BundleProblem] | None = None) -> str:
    detail = wire.ErrorDetail(code=code, message=message, problems=problems or [])
    return wire.ErrorReply(error=detail).model_dump_json()


def forward_to_django(request: httpx.Request) -> httpx.Response:
    """Answer an httpx request with Kanon's Django application, through Django's test client:
    the CLI talks to a real server, and no socket is opened."""
    response = Client().generic(
        request.method,
        request.url.raw_path.decode(),
        data=request.content,
        content_type=request.headers.get("Content-Type", ""),
        headers={"Authorization": request.headers["Authorization"]},
    )
    return httpx.Response(
        response.status_code,
        content=response.content,
        headers={"Content-Type": response["Content-Type"]},
    )
