"""Redaction detectors at startup: the engine is asked, not loaded from (issue #74, v0.8.0).

Until v0.8.0 this module tested the API-process warm-up: a ~10 s Presidio build and a ~12 s
toxic-bert load moved off the first masked request, behind a build lock. The models now run in
the engine, so there is nothing to build or lock here; the warm-up became a probe
(``redaction/detector_probe.py``) that asks the engine once whether it serves the detectors and
logs what it does not. Two things are still under test:

1. **The gate.** Redaction is opt-out, so a deployment where nobody enabled it must not even
   ask. ``redaction_is_in_use`` is the whole decision and has to say *no* by default.
2. **The probe.** It runs on a daemon thread (the lifespan pays only ``Thread.start()``), it
   names an unavailable detector, it checks the GLiNER model only when the setting asks for it,
   and a failure never reaches startup.
"""

from __future__ import annotations

import logging
import threading
import time

import pytest

from app.core import redaction_defaults
from app.services.redaction import detector_probe
from app.services.redaction.config import redaction_is_in_use
from tests.fixtures.fake_text_engine import install_no_engine

# --------------------------------------------------------------------- the gate


@pytest.fixture
def no_redaction_anywhere(db_session):
    """Make "nobody redacts" an actual precondition, not an assumption.

    ``db_session`` is a savepoint that is always rolled back, so deleting these rows
    is confined to the test. Asserting the default against whatever the shared dev
    database happens to contain would be a test that passes for the wrong reason.
    """
    from app import models

    db_session.query(models.UserSetting).filter(
        models.UserSetting.setting_key == "redaction_enabled"
    ).delete(synchronize_session=False)
    db_session.query(models.SystemSettings).filter(
        models.SystemSettings.key.in_(
            ["redaction.force_pii", "redaction.force_toxicity", "redaction.force_profanity"]
        )
    ).delete(synchronize_session=False)
    db_session.flush()


# --------------------------------------------------------------------- the gate


def test_a_deployment_where_nobody_redacts_is_not_probed(db_session, no_redaction_anywhere):
    """The opt-out default: no users, no floor, no reason to ask."""
    assert redaction_is_in_use(db_session) is False


def test_one_user_enabling_redaction_is_enough_to_probe(
    db_session, normal_user, no_redaction_anywhere
):
    """A single opted-in user makes the PII detector run on their first masked answer.

    The gate is deliberately not "does anyone mask the pii *category*": every inline
    masker runs ``detection_config_for_all()``, which runs all detectors whatever the
    user's categories are. This user enables redaction and sets NO categories, which
    is exactly the case a category-based gate would wrongly skip.
    """
    from app import models

    db_session.add(
        models.UserSetting(
            user_id=normal_user.id, setting_key="redaction_enabled", setting_value="true"
        )
    )
    db_session.flush()

    assert redaction_is_in_use(db_session) is True


def test_a_user_who_turned_redaction_off_does_not_trigger_a_probe(
    db_session, normal_user, no_redaction_anywhere
):
    """Control: a present row is not the same as an enabled one.

    Without this, a gate implemented as "does a redaction_enabled row exist" would
    pass the test above and probe on every deployment that ever rendered the settings
    page.
    """
    from app import models

    db_session.add(
        models.UserSetting(
            user_id=normal_user.id, setting_key="redaction_enabled", setting_value="false"
        )
    )
    db_session.flush()

    assert redaction_is_in_use(db_session) is False


def test_an_admin_force_floor_probes_even_with_every_user_opted_out(
    db_session, normal_user, no_redaction_anywhere
):
    """The floor turns masking on for everyone, so it must probe on its own.

    ``resolve_effective_config`` computes ``enabled = user_enabled or
    bool(forced_categories)``, so a forced category overrides the user rows the gate
    would otherwise be reading — which is why the floor is checked separately rather
    than inferred from user preferences.
    """
    from app import models
    from app.services.system import system_settings_service

    db_session.add(
        models.UserSetting(
            user_id=normal_user.id, setting_key="redaction_enabled", setting_value="false"
        )
    )
    system_settings_service.set_setting(db_session, "redaction.force_pii", True)
    db_session.flush()

    assert redaction_is_in_use(db_session) is True


# -------------------------------------------------------------------- the probe


def test_a_serving_engine_reports_both_detectors_available(fake_text_engine):
    assert detector_probe.probe_detectors(use_gliner=False) == {"pii": True, "toxicity": True}
    assert fake_text_engine.pii_requests == [], "the probe asks capacity, it sends no text"


def test_no_engine_reports_both_unavailable_and_names_them(monkeypatch, caplog):
    install_no_engine(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=detector_probe.__name__):
        status = detector_probe.probe_detectors(use_gliner=False)

    assert status == {"pii": False, "toxicity": False}
    warned = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "pii" in warned and "toxicity" in warned


def test_the_gliner_model_is_required_only_when_the_setting_asks(fake_text_engine):
    """GLiNER off: the span model is not needed. On and not served: PII is unavailable."""
    assert detector_probe.probe_detectors(use_gliner=False)["pii"] is True
    assert detector_probe.probe_detectors(use_gliner=True)["pii"] is False

    fake_text_engine.models.add(redaction_defaults.REDACTION_PII_GLINER_MODEL)
    assert detector_probe.probe_detectors(use_gliner=True)["pii"] is True


def test_the_probe_thread_does_not_block_the_caller(monkeypatch):
    """``start_detector_probe`` must return immediately — the lifespan calls it."""
    released = threading.Event()
    entered = threading.Event()

    def _slow_gate():
        entered.set()
        released.wait(timeout=10)

    monkeypatch.setattr(detector_probe, "_probe_if_in_use", _slow_gate)

    started = time.perf_counter()
    thread = detector_probe.start_detector_probe()
    elapsed = time.perf_counter() - started

    try:
        assert entered.wait(timeout=5), "the probe thread never started"
        assert thread.is_alive()
        assert detector_probe.start_detector_probe() is thread, "a second start reuses it"
        assert elapsed < 0.5, "start_detector_probe blocked on the probe"
    finally:
        released.set()
        thread.join(timeout=5)


def test_the_probe_is_skipped_when_nothing_redacts(monkeypatch):
    """The gate is wired to the probe, not merely defined beside it."""
    probes: list[bool] = []
    monkeypatch.setattr("app.services.redaction.config.redaction_is_in_use", lambda _db: False)
    monkeypatch.setattr(
        detector_probe, "probe_detectors", lambda *, use_gliner: probes.append(use_gliner)
    )

    detector_probe._probe_if_in_use()

    assert probes == [], "the engine was asked on a deployment that never redacts"


def test_a_redacting_deployment_is_probed_with_its_gliner_setting(monkeypatch):
    """The other half of the gate, and the setting it reads is the DB-backed one."""
    probes: list[bool] = []
    monkeypatch.setattr("app.services.redaction.config.redaction_is_in_use", lambda _db: True)
    monkeypatch.setattr(
        "app.services.system.system_settings_service.get_setting_bool", lambda _db, key, _d: True
    )
    monkeypatch.setattr(
        detector_probe, "probe_detectors", lambda *, use_gliner: probes.append(use_gliner)
    )

    detector_probe._probe_if_in_use()

    assert probes == [True]


def test_a_probe_failure_never_raises_into_startup(monkeypatch, caplog):
    def _boom(*, use_gliner):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr("app.services.redaction.config.redaction_is_in_use", lambda _db: True)
    monkeypatch.setattr(detector_probe, "probe_detectors", _boom)

    with caplog.at_level(logging.WARNING, logger=detector_probe.__name__):
        detector_probe._probe_if_in_use()

    assert any(r.exc_info for r in caplog.records)
