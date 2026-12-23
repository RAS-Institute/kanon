"""`kanon catalogue`: check a bundle on the author's machine, push it, read its validation.

The author's cycle (docs/catalogue-authoring.md): `validate` until no problem is left, `push`
to store the bundle on the server as a draft, then `status` to see what validators rejected and
why. Every problem is printed as `file: pointer: message`, one per line.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from kanon.cli.client import KanonClient
from kanon.cli.config import Connection
from kanon.cli.errors import ExitCode, ServerRefusedError
from kanon_catalogue import wire
from kanon_catalogue.bundle import pack
from kanon_catalogue.errors import BundleInvalid, Problem, QuoteProblem
from kanon_catalogue.hashing import bundle_hash
from kanon_catalogue.loader import Bundle, load_bundle
from kanon_catalogue.verify import verify_quotes


def validate(directory: Path, out: TextIO) -> ExitCode:
    """Load the bundle and verify its quotations; print every problem."""
    bundle = _checked_bundle(directory, out)
    if bundle is None:
        return ExitCode.PROBLEMS
    out.write(f"{directory}: no problems found in {sum(1 for _ in bundle.records())} records\n")
    return ExitCode.OK


def hash_bundle(directory: Path, out: TextIO) -> ExitCode:
    """Print the bundle hash of a bundle whose files are in the format."""
    try:
        bundle = load_bundle(directory)
    except BundleInvalid as error:
        _write_problems(out, error.problems)
        return ExitCode.PROBLEMS
    out.write(f"{bundle_hash(bundle)}\n")
    return ExitCode.OK


def push(directory: Path, connection: Connection, out: TextIO) -> ExitCode:
    """Check the bundle locally, then pack and upload it. Nothing is sent if it has problems:
    the server would refuse it for the same reasons."""
    bundle = _checked_bundle(directory, out)
    if bundle is None:
        return ExitCode.PROBLEMS
    try:
        reply = KanonClient(connection).push(pack(bundle))
    except ServerRefusedError as error:
        _write_problems(out, error.problems)
        raise
    out.write(f"{reply.framework} {reply.version}: {reply.outcome}\n")
    _write_version(out, reply, indent="  ")
    for layer in reply.national_layers:
        out.write(f"  national layer {layer.member_state} {layer.version}: {layer.outcome}\n")
        _write_version(out, layer, indent="    ")
    return ExitCode.OK


def status(framework: str, version: str, connection: Connection, out: TextIO) -> ExitCode:
    """Print the validation counts of a version and of its national layers, and each rejected
    record with the validator's note, so the extraction side knows what to correct."""
    reply = KanonClient(connection).validation(framework, version)
    out.write(f"{reply.framework} {reply.version}\n")
    _write_version(out, reply, indent="  ")
    _write_rejected(out, reply.records, indent="  ")
    for layer in reply.national_layers:
        out.write(f"national layer {layer.member_state} {layer.version}\n")
        _write_version(out, layer, indent="  ")
        _write_rejected(out, layer.records, indent="  ")
    return ExitCode.OK


def _checked_bundle(directory: Path, out: TextIO) -> Bundle | None:
    try:
        bundle = load_bundle(directory)
    except BundleInvalid as error:
        _write_problems(out, error.problems)
        return None
    if problems := verify_quotes(bundle):
        _write_problems(out, problems)
        return None
    return bundle


def _write_problems(
    out: TextIO, problems: Iterable[Problem | QuoteProblem | wire.BundleProblem]
) -> None:
    for problem in problems:
        key = getattr(problem, "key", None)
        message = problem.message if key is None else f"{problem.message} (record {key})"
        out.write(f"{problem.file}: {problem.pointer}: {message}\n")


def _write_version(out: TextIO, version: wire.VersionFields, indent: str) -> None:
    counts = version.validation
    out.write(f"{indent}state: {version.state}\n")
    out.write(f"{indent}hash: {version.bundle_hash}\n")
    out.write(
        f"{indent}records: {counts.unvalidated} unvalidated, {counts.accepted} accepted, "
        f"{counts.rejected} rejected\n"
    )


def _write_rejected(out: TextIO, records: Iterable[wire.RecordValidation], indent: str) -> None:
    for record in records:
        if record.state is wire.ValidationState.REJECTED:
            out.write(f"{indent}rejected {record.record_type} {record.key}: {record.note}\n")
