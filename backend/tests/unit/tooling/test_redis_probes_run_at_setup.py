"""Two test modules probed Redis while being collected, in every xdist worker (4 s each when it is down).

Collection runs the whole module body in every worker of every invocation, so a probe there is paid
workers x invocations times. The probe belongs in a fixture that calls ``pytest.skip``
(docs.pytest.org/en/stable/how-to/skipping.html), which decides the same skip with the same reason
at setup, once per worker, and only when a dependent test is selected.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parents[2]


def _load(relative: str) -> object:
    path = _TESTS / "unit" / relative
    spec = importlib.util.spec_from_file_location(f"_probe_check_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_importing_the_rate_limiter_tests_opens_no_redis_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import redis

    opened: list[object] = []

    def _count(*args: object, **kwargs: object) -> None:
        opened.append(kwargs)
        raise AssertionError("a Redis client was built while collecting")

    monkeypatch.setattr(redis, "Redis", _count)
    _load("media_sources/test_youtube_rate_limiter.py")
    assert opened == []


def test_importing_the_settings_cache_tests_touches_no_redis_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.system.redis_cache_service import RedisCacheService

    touched: list[str] = []

    def _count(self: object) -> None:
        touched.append("redis")

    monkeypatch.setattr(RedisCacheService, "redis", property(_count))
    _load("system/test_settings_cache.py")
    assert touched == []
