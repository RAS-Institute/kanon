"""The API, from the CLI's side: upload a packed bundle, read a version's validation, start an
evaluation and read it.

Redirects are not followed: a server that redirects an upload is misconfigured, and following
it would send the bundle, and the token, somewhere the user did not name.
"""

from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError

from kanon.cli.config import Connection
from kanon.cli.errors import ServerRefusedError, ServerUnreachableError, UnexpectedReplyError
from kanon_catalogue import wire

CATALOGUE = "/api/v1/catalogue"
EVALUATION = "/api/v1/evaluation"
# Importing a large bundle verifies every quotation on the server, which can take a while.
TIMEOUT = httpx.Timeout(10.0, read=300.0)


class KanonClient:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def push(self, archive: bytes) -> wire.BundleImport:
        response = self._send(
            "POST",
            f"{CATALOGUE}/bundles",
            content=archive,
            headers={"Content-Type": wire.BUNDLE_MEDIA_TYPE},
        )
        return _parsed(wire.BundleImport, response)

    def validation(self, framework: str, version: str) -> wire.CatalogueValidation:
        path = f"{CATALOGUE}/versions/{quote(framework, safe='')}/{quote(version, safe='')}"
        response = self._send("GET", f"{path}/validation")
        return _parsed(wire.CatalogueValidation, response)

    def start_evaluation(self, gold_set: UUID) -> wire.EvaluationRun:
        response = self._send("POST", f"{EVALUATION}/gold-sets/{gold_set}/runs")
        return _parsed(wire.EvaluationRun, response)

    def evaluation(self, run: UUID) -> wire.EvaluationRun:
        return _parsed(wire.EvaluationRun, self._send("GET", f"{EVALUATION}/runs/{run}"))

    def _send(
        self,
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        server = self._connection.server
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as http:
                response = http.request(
                    method,
                    f"{server}{path}",
                    content=content,
                    headers={
                        **(headers or {}),
                        "Authorization": f"Bearer {self._connection.token}",
                    },
                )
        except httpx.HTTPError as error:
            raise ServerUnreachableError(server, type(error).__name__) from error
        if not response.is_success:
            raise _refusal(response)
        return response


def _parsed[M: BaseModel](model: type[M], response: httpx.Response) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError as error:
        raise UnexpectedReplyError(str(response.url), error.error_count()) from error


def _refusal(response: httpx.Response) -> ServerRefusedError:
    try:
        detail = wire.ErrorReply.model_validate_json(response.content).error
    except ValidationError:
        return ServerRefusedError(response.status_code, "unexpected_reply", "", [])
    return ServerRefusedError(response.status_code, detail.code, detail.message, detail.problems)
