"""The upgrade's logs never carry a storage key: engine and storage failures log a fixed text
plus the status or the error class, never the error's own message (which can quote the key)."""

from __future__ import annotations

import logging

import pytest

from app.engine_client.errors import engine_error_for
from app.services.voiceprint_upgrade import embed_phase
from app.services.voiceprint_upgrade.runner import run_one_step
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


@pytest.fixture
def ready(monkeypatch, db_session, normal_user):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    file_id = world.file()
    world.speaker(file_id)
    key = next(iter(world.media_present))
    run = world.run()
    drive(world, run, until="embed_3")
    return world, run, key


def test_an_engine_refusal_logs_its_status_not_its_text(ready, caplog):
    world, run, key = ready
    world.engine.error = engine_error_for(
        "FAILED_PRECONDITION", message=f"cannot read s3://media/{key}"
    )
    with caplog.at_level(logging.DEBUG):
        run_one_step(run.uuid)
    assert "FAILED_PRECONDITION" in caplog.text
    assert key not in caplog.text, "a storage key reached the log"


def test_a_storage_failure_logs_its_class_not_its_text(ready, caplog, monkeypatch):
    world, run, key = ready

    def fail(path):
        raise OSError(f"connection reset while reading {path}")

    monkeypatch.setattr(embed_phase.objects_minio_service, "object_exists_and_size", fail)
    with caplog.at_level(logging.DEBUG):
        run_one_step(run.uuid)
    assert "OSError" in caplog.text
    assert key not in caplog.text, "a storage key reached the log"
