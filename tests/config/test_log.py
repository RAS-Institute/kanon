import json
import logging

import pytest

from kanon.audit.banned_keys import BANNED_KEYS
from kanon.config.log import BannedKeysFilter, JsonFormatter


def emit(record: logging.LogRecord) -> dict[str, object]:
    assert BannedKeysFilter().filter(record)
    entry: dict[str, object] = json.loads(JsonFormatter().format(record))
    return entry


def test_filter_drops_the_banned_extra_keys() -> None:
    record = logging.makeLogRecord(
        {
            "msg": "document parsed",
            "text": "passage text",
            "passage": "passage text",
            "api_key": "test-only-key",
            "filename": "contract.pdf",
            "document_id": 7,
        }
    )

    entry = emit(record)

    assert BANNED_KEYS.isdisjoint(entry)
    assert entry["document_id"] == 7


def test_filter_drops_banned_keys_passed_as_extra(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("kanon.test")
    logger.addFilter(BannedKeysFilter())
    try:
        with caplog.at_level(logging.INFO, logger="kanon.test"):
            logger.info("parsed", extra={"text": "passage text", "api_key": "k", "pages": 3})
    finally:
        logger.filters.clear()

    (record,) = caplog.records
    assert not hasattr(record, "text")
    assert not hasattr(record, "api_key")
    assert record.__dict__["pages"] == 3


def test_formatter_writes_one_json_object_with_level_logger_and_message() -> None:
    record = logging.makeLogRecord(
        {"name": "kanon.web", "levelname": "WARNING", "msg": "%s items", "args": (3,)}
    )

    entry = emit(record)

    assert entry["level"] == "WARNING"
    assert entry["logger"] == "kanon.web"
    assert entry["message"] == "3 items"
    assert "time" in entry


def test_formatter_includes_the_exception() -> None:
    error = ValueError("boom")
    record = logging.makeLogRecord({"msg": "failed", "exc_info": (ValueError, error, None)})

    entry = emit(record)

    assert "ValueError: boom" in str(entry["exception"])


def test_a_document_name_cannot_be_passed_as_the_filename_extra() -> None:
    logger = logging.getLogger("kanon.test")

    with pytest.raises(KeyError, match="filename"):
        logger.info("parsed", extra={"filename": "contract.pdf"})


def test_formatter_writes_only_the_type_of_an_object_extra() -> None:
    class ClientSocket:
        def __repr__(self) -> str:
            return "<socket raddr=('192.0.2.1', 50000)>"

    record = logging.makeLogRecord({"msg": "GET /", "request": ClientSocket(), "status_code": 200})

    entry = emit(record)

    assert entry["request"] == "ClientSocket"
    assert entry["status_code"] == 200
