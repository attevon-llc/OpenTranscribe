"""Two silent limits in the v4 migration (issue #657, defect 6).

1. The presigned URL for migration source audio was a flat 2h, unrelated to
   the deployment's actual signing-credential ceiling
   (``PRESIGNED_URL_MAX_SECONDS`` / ``clamp_presigned_expiry``).
2. The Redis progress TTL is now a named constant (``MIGRATION_STATUS_TTL_SECONDS``,
   72h) instead of a bare ``86400`` repeated in two places (the initial SET
   and the Lua increment script), so both stay in sync by construction.
"""

from __future__ import annotations

import pytest

from app.services.embeddings import migration_progress_service as progress_mod
from app.tasks.embeddings import migration_pipeline as pipeline_mod


@pytest.mark.unit
class TestMigrationPresignedUrlUsesDeploymentCeiling:
    def test_presigned_expiry_no_longer_hardcoded_two_hours(self):
        import inspect

        source = inspect.getsource(pipeline_mod.prepare_file)
        assert "hours=2" not in source
        assert "max_presigned_seconds" in source


@pytest.mark.unit
class TestMigrationStatusTtlIsANamedConstantUsedEverywhere:
    def test_ttl_constant_used_in_start_and_increment(self):
        assert progress_mod.MIGRATION_STATUS_TTL_SECONDS > 24 * 60 * 60
        # The Lua script takes the TTL as ARGV[4] rather than a bare literal,
        # so it can never drift from the constant used by start_migration(), and
        # every increment slides the STATUS key's TTL (KEYS[1]): the counters
        # moving out of the status blob must not stop a long migration from
        # keeping its status alive.
        lua = progress_mod.MigrationProgressService._INCREMENT_LUA
        assert 'redis.call("EXPIRE", KEYS[1], ARGV[4])' in lua
        assert "86400" not in lua
