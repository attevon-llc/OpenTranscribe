"""Issue #661 phase 1.4 — EngineConfig must never fall back to a bare "/tmp".

The dataclass default predated ``ENGINE_SHARED_VOLUME_DEFAULT`` and was never updated when it
was introduced (issue #661 E0). A bare "/tmp" is world-writable and never the shared-volume
mount, so a config built without the key silently pointed the engine at a container-local
scratch dir the engine cannot see.
"""

from __future__ import annotations

from app.core.scratch_paths import ENGINE_SHARED_VOLUME_DEFAULT
from app.transcription.engine.config import EngineConfig


def test_dataclass_default_is_not_bare_tmp():
    assert EngineConfig().shared_volume_path == ENGINE_SHARED_VOLUME_DEFAULT
    assert EngineConfig().shared_volume_path != "/tmp"  # noqa: S108 -- asserting NON-equality to a bare tmp path, not creating one
