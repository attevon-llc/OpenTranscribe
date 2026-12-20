"""A fresh install names the object store root user and the database the services need.

2026-12-20: the lite smoke (2d) ran a prod stack from a generated ``.env`` built on ``.env.example``,
which carried only ``MINIO_ROOT_PASSWORD``. Silo, unlike the MinIO it forked, exits with
"Missing credential environment variable MINIO_ROOT_USER", so the stack never became healthy.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]


def _minio_environment(compose_text: str) -> list[str]:
    service = yaml.safe_load(compose_text)["services"]["minio"]
    return [str(item) for item in service["environment"]]


def test_the_minio_service_sets_a_root_user_with_the_default_the_backend_uses() -> None:
    env = _minio_environment((REPO / "docker-compose.yml").read_text())
    assert "MINIO_ROOT_USER=${MINIO_ROOT_USER:-minioadmin}" in env


def test_the_postgres_service_creates_the_database_the_backend_connects_to() -> None:
    service = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]["postgres"]
    env = [str(item) for item in service["environment"]]
    assert "POSTGRES_DB=${POSTGRES_DB:-opentranscribe}" in env
    assert "POSTGRES_USER=${POSTGRES_USER:-postgres}" in env


def test_the_env_example_names_the_root_user_beside_its_password() -> None:
    lines = (REPO / ".env.example").read_text().splitlines()
    assert "MINIO_ROOT_USER=minioadmin" in lines
    assert any(line.startswith("MINIO_ROOT_PASSWORD=") for line in lines)


def test_the_check_fails_on_the_compose_file_before_the_fix() -> None:
    """Control: the same assertion over the pre-fix service definition is false."""
    before = "services:\n  minio:\n    environment:\n      - MINIO_UPDATE=off\n"
    assert "MINIO_ROOT_USER=${MINIO_ROOT_USER:-minioadmin}" not in _minio_environment(before)
