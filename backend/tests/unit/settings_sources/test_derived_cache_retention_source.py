"""The derived-cache lifecycle rule is owned by the admin (DB) setting, never by .env.

``VideoProcessingService`` is built per request and per task, with no database session. It used
to bootstrap an ``expire-derived-cache`` rule from ``DERIVED_CACHE_RETENTION_DAYS`` whenever the
rule was absent, so an admin who saved "keep forever" (0, which removes the rule) in
Settings > Cache had the .env window re-created by the next request. The authoritative apply is
``cache_management_service.apply_retention`` (DB over env), run at every process start and on
every change.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from app.core.config import settings
from app.services.media.video_processing_service import VideoProcessingService


def test_constructing_the_service_never_writes_the_env_retention_rule(monkeypatch):
    monkeypatch.setattr(settings, "DERIVED_CACHE_RETENTION_DAYS", 7)
    minio = MagicMock()
    minio.bucket_exists.return_value = True

    VideoProcessingService(minio)

    derived_rules = [
        call
        for call in minio.ensure_prefix_expiry.call_args_list
        if call.kwargs.get("rule_id") == "expire-derived-cache"
    ]
    assert derived_rules == []
