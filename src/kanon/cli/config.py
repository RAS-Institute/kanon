"""Where the CLI finds the server and the API token.

The token comes from the `KANON_TOKEN` environment variable or from a file named with
`--token-file`, never from a command-line argument: an argument's value is visible to every
user of the machine in the process list and is kept in shell history.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from kanon.cli.errors import PlainHttpError, ServerUrlError, TokenFileError, TokenMissingError

TOKEN_VARIABLE = "KANON_TOKEN"  # noqa: S105 -- the name of a variable, not a secret


@dataclass(frozen=True)
class Connection:
    server: str
    token: str

    def __repr__(self) -> str:
        # The token never appears in a traceback or a debugging print of this object.
        return f"Connection(server={self.server!r}, token=<hidden>)"


def connection(server: str, token_file: Path | None, environ: Mapping[str, str]) -> Connection:
    """The server and token to use; `--token-file`, when given, wins over `KANON_TOKEN`."""
    return Connection(server=_checked_server(server), token=_token(token_file, environ))


# The only hosts plain http:// may reach:
# anywhere else the bearer token would cross a network in clear text.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _checked_server(server: str) -> str:
    parts = urlsplit(server)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ServerUrlError(server)
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        raise PlainHttpError(server)
    return server.rstrip("/")


def _token(token_file: Path | None, environ: Mapping[str, str]) -> str:
    if token_file is not None:
        try:
            token = token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as error:
            raise TokenFileError(str(token_file), type(error).__name__) from error
        if not token:
            raise TokenFileError(str(token_file), "the file is empty")
        return token
    token = environ.get(TOKEN_VARIABLE, "").strip()
    if not token:
        raise TokenMissingError(TOKEN_VARIABLE)
    return token
