"""Parse a stored file in a child process that is killed when it runs past a deadline, and
whose memory is limited.

Parsing runs in the worker with a timeout (docs/ARCHITECTURE.md section 10). A thread cannot be
stopped from outside, so a parser caught in a loop by a crafted file would keep running after the
job gave up on it; a process can be killed. The child is spawned, not forked: the worker runs tasks
in threads, and forking a threaded process can copy a lock another thread holds.

The child's address space is limited too: a small file can expand to gigabytes once
parsed, and the worker shares its machine with the database, which the system's
out-of-memory killer might otherwise pick. Past the limit an allocation fails with
`MemoryError`, which the child reports as `ParseMemoryLimitError`.

The child sends back either the list of blocks or the message (a string) of the
`DocumentParseError` it met. It does not send the exception itself: Kanon's errors take their
context as constructor arguments, which unpickling does not reproduce.

Any other exception ends the child without an answer. Its message may quote the file (a number that
does not parse is quoted in full), and an uncaught exception's traceback goes to stderr, which is
the worker's log. So the child logs only the exception's type and where it was raised
(docs/ARCHITECTURE.md section 8).
"""

import logging
import multiprocessing
import os
import resource
import sys
import traceback
from multiprocessing.connection import Connection
from typing import Final

import django

from kanon.documents.errors import (
    DocumentParseError,
    ParseMemoryLimitError,
    ParserStoppedError,
    ParseTimeoutError,
)
from kanon.documents.parsing.blocks import ParsedBlock
from kanon.documents.parsing.registry import parser_for

logger = logging.getLogger(__name__)

PARSE_TIMEOUT_SECONDS: Final = 120.0

# The blocks, or the message of the error that refused the file.
type _Outcome = list[ParsedBlock] | str


def parse_within(
    media_type: str, content: bytes, timeout_seconds: float, memory_limit_bytes: int
) -> list[ParsedBlock]:
    """The blocks of the file whose bytes are `content`, parsed by the parser for `media_type`
    in a child process that may use at most `memory_limit_bytes` of address space. The bytes
    are sent to the child, which opens no file.

    Raises the parser's `DocumentParseError` (rebuilt from its message), `ParseMemoryLimitError`
    when the child ran out of memory, `ParseTimeoutError` when it is still running after
    `timeout_seconds`, or `ParserStoppedError` when it ends without an answer.
    """
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(
        target=_parse_in_child, args=(media_type, content, memory_limit_bytes, sender)
    )
    child.start()
    sender.close()
    try:
        outcome = _receive(receiver, timeout_seconds)
    finally:
        child.kill()
        child.join()
        receiver.close()
    if isinstance(outcome, str):
        raise DocumentParseError(outcome)
    return outcome


def _receive(receiver: Connection, timeout_seconds: float) -> _Outcome:
    if not receiver.poll(timeout_seconds):
        raise ParseTimeoutError(timeout_seconds)
    try:
        outcome: _Outcome = receiver.recv()
    except EOFError:
        # The child closed its end without sending: it crashed or was killed by the system.
        raise ParserStoppedError from None
    return outcome


def _parse_in_child(
    media_type: str, content: bytes, memory_limit_bytes: int, sender: Connection
) -> None:
    # Django's setup imports numpy (pgvector's field for the vector columns of
    # `kanon.matching.models`), and numpy's OpenBLAS reserves about 64 MiB of address space per
    # thread when it loads, one thread per CPU: on a many-core machine that alone would exceed
    # the limit below. A parser does no linear algebra, so one thread is set before the load.
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    # A spawned interpreter starts with no Django; the errors' messages need its translations.
    django.setup()
    # The limit covers the whole address space, Django's included (about 0.2 GiB).
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit_bytes, memory_limit_bytes))
    try:
        sender.send(_outcome(media_type, content, memory_limit_bytes))
    except Exception as error:  # noqa: BLE001 -- the process boundary; an uncaught one is printed
        _log_without_message(error)
        sys.exit(1)
    sender.close()


def _log_without_message(error: Exception) -> None:
    # The innermost frames: a recursion error has a thousand.
    frames = traceback.extract_tb(error.__traceback__, limit=-10)
    logger.error(
        "the parsing process stopped on an unexpected error",
        extra={
            "error_type": type(error).__name__,
            "raised_at": [f"{frame.filename}:{frame.lineno} {frame.name}" for frame in frames],
        },
    )


def _outcome(media_type: str, content: bytes, memory_limit_bytes: int) -> _Outcome:
    try:
        return parser_for(media_type).parse(content)
    except DocumentParseError as error:
        return str(error)
    except MemoryError:
        # The message is built after the handler: while it runs, the traceback keeps the
        # parser's frames, and with them what it had built, in memory.
        pass
    return str(ParseMemoryLimitError(memory_limit_bytes))
