"""Backfill and media task outages must fail or be recorded, never read as a zero count."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock
from unittest.mock import patch

from kombu.exceptions import OperationalError as BrokerUnavailableError
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError


def _os_down() -> OpenSearchConnectionError:
    return OpenSearchConnectionError("N/A", "down", Exception("down"))


def test_failed_summary_reset_returns_false_with_traceback(caplog):
    from app.tasks.summaries import summary_retry as mod

    media_file = MagicMock(status="completed", id=3)
    db = MagicMock()
    db.commit.side_effect = BrokerUnavailableError("broker down")

    with (
        patch("app.services.access.uuid_helpers.get_by_uuid_optional", return_value=media_file),
        caplog.at_level(logging.ERROR, logger=mod.logger.name),
    ):
        assert mod.reset_summary_for_retry(db, "u-1") is False

    rec = [r for r in caplog.records if "Error resetting summary" in r.getMessage()]
    assert rec and rec[0].exc_info is not None
    db.rollback.assert_called_once()
