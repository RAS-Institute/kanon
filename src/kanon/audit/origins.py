"""Where a change came from, and the one rule for reading who started an audit event.

An event records who started it in two fields. `actor` is the person, when the writer knows
one. `origin` is the way the change came in:

- `web`: a request from a browser session, the Django admin included;
- `api`: a request authenticated by an API token;
- `cli`: a management command run at the server;
- `worker`: a background job.

The rule: an event with an actor was started by that person, through its origin. An event with
no actor and origin `cli` was started by the operator at the server's command line, who holds
every right the database grants already (`is_operator` below; the services of `accounts` and
`ai` let that operator act as staff and as superuser, and nobody else without an actor). An
event with no actor and origin `worker` was started by the system. An event with no actor and
origin `web` or `api` was written by a layer that is not told the person, such as the model
gateway's call event; the change that made the call names its person in its own event. Events
written before this field existed (audit migration 0004) have no origin.

Each entry point declares its origin once, around everything it runs: `AuditOriginMiddleware`
for requests, the API's operation decorator for token requests, each management command and
each task. `record` reads the declaration and refuses to write an event without one. The tests
run every request, command and task they drive with nothing declared, as production does
(`tests/conftest.py`), so an entry point that forgets is found by its first test that writes
an event. An entry point nested in another (the API inside a request) would inherit the outer
origin instead, so each has a test of the origin its events carry (`tests/audit/test_origins.py`).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import models
from django.utils.translation import gettext_lazy as _


class Origin(models.TextChoices):
    WEB = "web", _("Web")
    API = "api", _("API")
    CLI = "cli", _("Command line")
    WORKER = "worker", _("Worker")


# A context variable rather than a thread-local: each request, command and job runs in its own
# context, and a value declared in one cannot leak into the next run in the same thread,
# because `declared_origin` restores the previous value on the way out.
_declared: ContextVar[Origin | None] = ContextVar("kanon_audit_origin", default=None)


@contextmanager
def declared_origin(origin: Origin) -> Iterator[None]:
    """Run the block with `origin` declared; an inner declaration overrides an outer one (an
    API request is first a request)."""
    token = _declared.set(origin)
    try:
        yield
    finally:
        _declared.reset(token)


def current_origin() -> Origin | None:
    """The origin declared for the code running now, or None when no entry point declared one."""
    return _declared.get()


def is_operator(actor: object) -> bool:
    """Whether a call made with this actor is the operator at the server's command line: no
    actor, with origin `cli` declared. A call with no actor from any other origin is nobody.
    The only statement of this rule: every service that lets the operator act as staff or as
    superuser asks here, in `accounts` and in `ai`."""
    return actor is None and current_origin() == Origin.CLI
