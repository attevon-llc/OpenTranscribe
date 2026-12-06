"""Worker tuning knobs read through ``app.core.env`` honour their variable, default and floor."""

from __future__ import annotations

import pytest

from app.services.backup_recovery import collect_key_material


def _set(monkeypatch: pytest.MonkeyPatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


@pytest.mark.unit
def test_minio_kms_key_is_collected_only_when_set(monkeypatch):
    _set(monkeypatch, "MINIO_KMS_SECRET_KEY", "  kms-secret  ")
    assert collect_key_material()["MINIO_KMS_SECRET_KEY"] == "kms-secret"
    _set(monkeypatch, "MINIO_KMS_SECRET_KEY", None)
    assert "MINIO_KMS_SECRET_KEY" not in collect_key_material()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"), [(None, False), ("true", True), ("TRUE", True), ("1", False)]
)
def test_gpu_split_flag_requires_the_literal_true(monkeypatch, value, expected):
    from app.core.queues import gpu_split_enabled

    _set(monkeypatch, "ENGINE_GPU_SPLIT", value)
    assert gpu_split_enabled() is expected


@pytest.mark.unit
def test_build_stamps_come_from_the_environment_and_default_to_unknown(monkeypatch):
    from app.core import version

    _set(monkeypatch, "GIT_SHA", " abc1234 ")
    _set(monkeypatch, "BUILD_TIME", None)
    assert version._read_git_sha() == "abc1234"
    assert version._read_build_time() == version.UNKNOWN


@pytest.mark.unit
def test_shared_volume_path_defaults_when_unset(monkeypatch):
    from app.core.scratch_paths import ENGINE_SHARED_VOLUME_DEFAULT
    from app.core.scratch_paths import resolve_engine_shared_volume_path

    _set(monkeypatch, "ENGINE_SHARED_VOLUME_PATH", None)
    assert resolve_engine_shared_volume_path() == ENGINE_SHARED_VOLUME_DEFAULT
