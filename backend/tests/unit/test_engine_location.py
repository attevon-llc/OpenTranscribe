"""``OT_ENGINE_URL`` is the one place the backend learns where the engine listens."""

from __future__ import annotations

import pytest

from app.engine_client import client
from app.engine_client import location


def test_the_default_is_the_engine_service_of_the_compose_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(location.URL_ENV, raising=False)
    assert location.engine_base_url() == "http://ot-engine:8710"
    assert client.engine_target() == "ot-engine:8711"


def test_the_environment_wins_and_loses_its_whitespace_and_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(location.URL_ENV, " http://engine.internal:9000/ ")
    assert location.engine_base_url() == "http://engine.internal:9000"
    assert client.engine_target() == "engine.internal:8711"
