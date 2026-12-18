"""Tests for the migration lock service (ref-counted implementation).

Note: The migration lock is no longer used in the application — Celery
priorities handle task ordering. These tests verify the ref-counted
implementation in case it's needed in the future.
"""

from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError


class TestMigrationLockService:
    """Unit tests for MigrationLockService (ref-counted)."""

    @pytest.fixture(autouse=True)
    def _setup(self):
        """Create a fresh service instance with mocked Redis for each test."""
        from app.services.embeddings.migration_lock_service import MigrationLockService

        self.service = MigrationLockService()
        self.mock_redis = MagicMock()
        self.mock_redis.ping.return_value = True
        self.service._client = self.mock_redis

    # ---- deactivate (DECR-based) ----

    def test_deactivate_releases_lock_at_zero(self):
        self.mock_redis.decr.return_value = 0
        assert self.service.deactivate() is True
        self.mock_redis.delete.assert_called_once()

    def test_deactivate_decrements_but_keeps_lock(self):
        self.mock_redis.decr.return_value = 1  # Still held by another migration
        assert self.service.deactivate() is False
        self.mock_redis.delete.assert_not_called()

    def test_deactivate_cleans_up_negative_count(self):
        self.mock_redis.decr.return_value = -1  # Edge case
        assert self.service.deactivate() is True
        self.mock_redis.delete.assert_called_once()

    # ---- is_active ----

    def test_is_active_true_when_count_positive(self):
        self.mock_redis.get.return_value = "2"
        assert self.service.is_active() is True

    def test_is_active_false_when_key_missing(self):
        self.mock_redis.get.return_value = None
        assert self.service.is_active() is False

    def test_is_active_false_when_count_zero(self):
        self.mock_redis.get.return_value = "0"
        assert self.service.is_active() is False

    def test_a_redis_outage_reads_as_unknown_and_unknown_counts_as_active(self):
        """Fail closed: an unobservable lock must never read as "released"."""
        from app.services.embeddings.migration_lock_service import LockState

        self.service._client = None
        with patch("app.services.embeddings.migration_lock_service.get_request_redis") as mock_fn:
            mock_fn.side_effect = RedisConnectionError("down")
            assert self.service.state() is LockState.UNKNOWN
            assert self.service.is_active() is True

    def test_a_redis_error_on_the_read_itself_is_unknown_not_released(self):
        from app.services.embeddings.migration_lock_service import LockState

        self.mock_redis.get.side_effect = RedisConnectionError("dropped mid-read")
        # state() drops the client after the error and is_active() reconnects; keep that
        # reconnect failing too, whatever happens to answer on the default URL.
        with patch(
            "app.services.embeddings.migration_lock_service.get_request_redis",
            side_effect=RedisConnectionError("down"),
        ):
            assert self.service.state() is LockState.UNKNOWN
            assert self.service.is_active() is True

    def test_state_distinguishes_held_from_released(self):
        from app.services.embeddings.migration_lock_service import LockState

        self.mock_redis.get.return_value = "1"
        assert self.service.state() is LockState.ACTIVE
        self.mock_redis.get.return_value = None
        assert self.service.state() is LockState.RELEASED
