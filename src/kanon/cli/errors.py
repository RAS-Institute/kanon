"""Errors the `kanon` CLI reports to its user, each with the exit code it ends with.

No message here ever contains the API token: the token is read in `kanon.cli.config` and handed
to `kanon.cli.client`, and neither puts it into an error.
"""

from enum import IntEnum

from kanon_catalogue.wire import BundleProblem


class ExitCode(IntEnum):
    OK = 0
    # The bundle has problems, found locally or by the server. The author fixes the files.
    PROBLEMS = 1
    # The command line or its configuration is wrong; argparse uses the same code.
    USAGE = 2
    # The server could not be reached, refused the request, or answered something unexpected.
    SERVER = 3


class CliError(Exception):
    """A failure the CLI reports in one line and ends with `exit_code`."""

    exit_code = ExitCode.USAGE


class TokenMissingError(CliError):
    def __init__(self, variable: str) -> None:
        super().__init__(f"no API token: set {variable} or pass --token-file")


class TokenFileError(CliError):
    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"cannot read the token file {path}: {reason}")


class ServerUrlError(CliError):
    def __init__(self, url: str) -> None:
        super().__init__(f"--server must be an http:// or https:// URL, not {url!r}")


class PlainHttpError(CliError):
    def __init__(self, url: str) -> None:
        super().__init__(
            f"--server {url!r} uses plain http://, which would send the API token in clear text; "
            "use https://, or http:// only to localhost"
        )


class ServerUnreachableError(CliError):
    exit_code = ExitCode.SERVER

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"could not reach {url}: {reason}")


class UnexpectedReplyError(CliError):
    exit_code = ExitCode.SERVER

    def __init__(self, url: str, problem_count: int) -> None:
        super().__init__(
            f"{url} answered with a reply the CLI cannot read ({problem_count} problem(s)); "
            "is it a Kanon server of a matching version?"
        )


class EvaluationFailedError(CliError):
    exit_code = ExitCode.SERVER

    def __init__(self, reason: str) -> None:
        super().__init__(f"the evaluation failed: {reason}")


class EvaluationUnfinishedError(CliError):
    """The CLI stopped waiting; the evaluation goes on at the server."""

    exit_code = ExitCode.SERVER

    def __init__(self, state: str, waited_seconds: int, page: str) -> None:
        super().__init__(
            f"the evaluation is still {state} after {waited_seconds} seconds. It goes on at the "
            f"server, so do not start it again: its results will be at {page}. If it stays "
            "queued, ask your administrator whether Kanon's worker is running"
        )


class ServerRefusedError(CliError):
    """The server answered with an error. `problems` is not empty when it refused a bundle for
    its content, which the author can fix."""

    def __init__(self, status: int, code: str, message: str, problems: list[BundleProblem]) -> None:
        super().__init__(f"the server refused the request ({status} {code}): {message}")
        self.problems = problems
        self.exit_code = ExitCode.PROBLEMS if problems else ExitCode.SERVER
