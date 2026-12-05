"""Defense in depth: a service token that reaches a log line is masked (issue #1393)."""

from __future__ import annotations

import logging

from app.core import logging_config
from app.core.logging_config import ServiceTokenRedactionFilter

_ID = "0190a5b27c1d7e3f8a9b0c1d2e3f4a5b"
_TOKEN = f"otst_{_ID}_" + "Ab-_" * 10 + "xyz"


def _record(msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)


def test_a_token_in_the_message_is_masked_keeping_the_public_id() -> None:
    record = _record(f"header was Bearer {_TOKEN} today")
    assert ServiceTokenRedactionFilter().filter(record) is True
    assert record.getMessage() == f"header was Bearer otst_{_ID}_[redacted] today"


def test_a_token_in_the_args_is_masked() -> None:
    record = _record("value=%s n=%d", _TOKEN, 3)
    ServiceTokenRedactionFilter().filter(record)
    assert _TOKEN not in record.getMessage()
    assert record.getMessage() == f"value=otst_{_ID}_[redacted] n=3"


def test_other_text_is_left_alone() -> None:
    record = _record("user %s uploaded otst_notatoken", "alice")
    ServiceTokenRedactionFilter().filter(record)
    assert record.msg == "user %s uploaded otst_notatoken"
    assert record.args == ("alice",)


def test_the_root_handler_carries_the_filter() -> None:
    handler = logging_config._build_handler()
    assert any(isinstance(f, ServiceTokenRedactionFilter) for f in handler.filters)
