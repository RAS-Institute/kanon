"""The `kanon` command: argument parsing and exit codes. Each command lives in its own module.

The standard library's argparse, on purpose: the CLI has five commands and no need for a
dependency to parse them.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from kanon.cli import catalogue, evaluation
from kanon.cli.config import TOKEN_VARIABLE, connection
from kanon.cli.errors import CliError, ExitCode


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line `argv` (the process's arguments by default); return the exit code.

    Output goes to standard output, and a failure to standard error in one line.
    """
    arguments = _parser().parse_args(argv)
    try:
        return int(_run(arguments))
    except CliError as error:
        sys.stderr.write(f"kanon: {error}\n")
        return int(error.exit_code)


def _run(arguments: argparse.Namespace) -> ExitCode:
    out = sys.stdout
    command: str = arguments.command
    if command == "validate":
        return catalogue.validate(arguments.directory, out)
    if command == "hash":
        return catalogue.hash_bundle(arguments.directory, out)
    server = connection(arguments.server, arguments.token_file, os.environ)
    if command == "run":
        return evaluation.run(arguments.gold_set, server, out)
    if command == "push":
        return catalogue.push(arguments.directory, server, out)
    return catalogue.status(arguments.framework, arguments.version, server, out)


def _parser() -> argparse.ArgumentParser:
    # No abbreviated options, on every parser: argparse would otherwise read `--token X` as
    # `--token-file X`, and then report the token as the name of a file it could not read.
    parser = argparse.ArgumentParser(
        prog="kanon",
        description="Kanon command line: catalogue bundles and evaluations.",
        allow_abbrev=False,
    )
    groups = parser.add_subparsers(dest="group", required=True)
    commands = groups.add_parser(
        "catalogue",
        help="check, hash, upload a catalogue bundle and read its validation",
        allow_abbrev=False,
    ).add_subparsers(dest="command", required=True)

    validate = commands.add_parser(
        "validate", help="check a bundle's files and quotations", allow_abbrev=False
    )
    validate.add_argument("directory", type=Path)
    hash_command = commands.add_parser("hash", help="print a bundle's hash", allow_abbrev=False)
    hash_command.add_argument("directory", type=Path)

    push = commands.add_parser(
        "push", help="check, pack and upload a bundle as a draft", allow_abbrev=False
    )
    push.add_argument("directory", type=Path)
    _add_connection_arguments(push)

    status = commands.add_parser(
        "status",
        help="print a version's validation counts and rejected records",
        allow_abbrev=False,
    )
    status.add_argument("framework")
    status.add_argument("version")
    _add_connection_arguments(status)

    evaluations = groups.add_parser(
        "eval", help="measure the ranking against a gold set", allow_abbrev=False
    ).add_subparsers(dest="command", required=True)
    run = evaluations.add_parser(
        "run",
        help="evaluate a frozen gold set at the server and print a Markdown table",
        allow_abbrev=False,
    )
    run.add_argument(
        "--gold-set", type=UUID, required=True, help="the gold set's id, from its page's address"
    )
    _add_connection_arguments(run)
    return parser


def _add_connection_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--server", required=True, help="the Kanon server's base URL")
    command.add_argument(
        "--token-file",
        type=Path,
        help=f"a file holding the API token; without it the token is read from {TOKEN_VARIABLE}",
    )
