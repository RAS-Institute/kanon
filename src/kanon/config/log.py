"""Structured logging: one JSON object per line on stdout, with banned keys removed.

Kanon's logs never carry passage text, document names or API keys (docs/ARCHITECTURE.md section 8).
The filter is the backstop for a call site that passes one of them as an `extra` key by mistake.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Final

from kanon.audit.banned_keys import BANNED_KEYS

# Attributes every LogRecord has. Anything else on a record came from `extra=`.
_RECORD_ATTRIBUTES: Final = frozenset(
    logging.makeLogRecord({}).__dict__.keys() | {"message", "asctime", "taskName"}
)


class BannedKeysFilter(logging.Filter):
    """Remove the banned `extra` keys from a record before its handler formats it.

    `filename` is also a standard LogRecord attribute (the source file of the call), which other
    handlers read, so the filter leaves standard attributes alone. Logging itself refuses an
    `extra` key that would overwrite one, and JsonFormatter never writes standard attributes
    other than level, logger and message, so a document name cannot reach the output that way.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        for key in BANNED_KEYS - _RECORD_ATTRIBUTES:
            record.__dict__.pop(key, None)
        return True


class JsonFormatter(logging.Formatter):
    """Format a record as a JSON object: time, level, logger, message, then its extra keys."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry.update(
            (key, value)
            for key, value in sorted(record.__dict__.items())
            if key not in _RECORD_ATTRIBUTES
        )
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=_type_name, ensure_ascii=False)


def _type_name(value: object) -> str:
    # An object's repr can carry what a log line must not: Django's runserver passes its client
    # socket as `request`, whose repr holds the client's IP address. Only the type is written.
    return type(value).__name__
