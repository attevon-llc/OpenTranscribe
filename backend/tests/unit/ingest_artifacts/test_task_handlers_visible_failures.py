"""Task-module failure handlers: the failure is counted/recorded AND carries a traceback.

Covers the handlers that used to log ``str(exc)`` only.
"""

import logging
import uuid
from unittest.mock import MagicMock

import pytest
from kombu.exceptions import OperationalError as BrokerDown

from app.models.media import MediaFile
from app.tasks.ingest_artifacts import ingest_artifacts_task
from app.tasks.privacy import erasure_reconciliation


def _traceback_logged(caplog, fragment: str) -> bool:
    return any(fragment in r.getMessage() and r.exc_info for r in caplog.records)


def test_file_facts_dispatch_swallows_only_broker_outages(monkeypatch, caplog):
    task = MagicMock()
    monkeypatch.setattr(ingest_artifacts_task, "generate_file_facts_task", task)

    task.apply_async.side_effect = BrokerDown("broker unreachable")
    with caplog.at_level(logging.WARNING, logger=ingest_artifacts_task.logger.name):
        assert ingest_artifacts_task.dispatch_file_facts(7) is False
    assert _traceback_logged(caplog, "Failed to dispatch file_facts")

    task.apply_async.side_effect = TypeError("wrong kwargs: a bug, not an outage")
    with pytest.raises(TypeError):
        ingest_artifacts_task.dispatch_file_facts(7)


def test_hold_release_dispatch_swallows_only_broker_outages(monkeypatch, caplog):
    sweep = MagicMock()
    monkeypatch.setattr(erasure_reconciliation, "erasure_reconciliation_sweep", sweep)
    file = MediaFile(user_id=1, uuid=uuid.uuid4())

    sweep.delay.side_effect = BrokerDown("broker unreachable")
    with caplog.at_level(logging.WARNING, logger=erasure_reconciliation.logger.name):
        erasure_reconciliation.notify_hold_released(file)
    assert _traceback_logged(caplog, "Could not dispatch erasure reconciliation")

    sweep.delay.side_effect = AttributeError("a bug, not an outage")
    with pytest.raises(AttributeError):
        erasure_reconciliation.notify_hold_released(file)
