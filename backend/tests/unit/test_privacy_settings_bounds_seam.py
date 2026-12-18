"""The platform bounds seam over the privacy settings (#1132, plan 5.4).

Core bounds nothing. A registered resolver clamps what is read and refuses what is written; one
that raises or answers the wrong shape forces the consent requirements on and bounds nothing else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import pytest

import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.services.privacy import settings_registry as registry
from app.services.privacy.settings_bounds import RESOLVER_FAILED_REASON
from app.services.privacy.settings_bounds import PrivacySettingsBounds
from app.services.privacy.settings_bounds import SettingBound
from app.services.privacy.settings_bounds import reset_privacy_settings_bounds_resolver
from app.services.privacy.settings_bounds import set_privacy_settings_bounds_resolver

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.unit


class _Rows:
    def __init__(self, rows: list[tuple[str, str]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, str]]:
        return self._rows


class _Stored:
    def __init__(self, **stored: str) -> None:
        self.stored = {k.replace("__", "."): v for k, v in stored.items()}

    def execute(self, *_a: Any, **_k: Any) -> _Rows:
        return _Rows(list(self.stored.items()))


def _db(**stored: str) -> Session:
    return cast("Session", _Stored(**stored))


@pytest.fixture(autouse=True)
def _reset():
    reset_privacy_settings_bounds_resolver()
    yield
    reset_privacy_settings_bounds_resolver()


def test_core_bounds_nothing():
    current = registry.read_privacy_settings(_db(privacy__export_retention_hours="700"))
    assert current.bounds.by_key == {}
    assert current.get(d.PRIVACY_EXPORT_RETENTION_HOURS_KEY) == 700


def test_a_read_is_clamped_to_the_bound_and_a_forced_value_wins():
    set_privacy_settings_bounds_resolver(
        lambda db, org: PrivacySettingsBounds(
            by_key={
                d.PRIVACY_EXPORT_RETENTION_HOURS_KEY: SettingBound(maximum=72, reason="tier"),
                privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: SettingBound(
                    forced=False, reason="region"
                ),
            }
        )
    )
    current = registry.read_privacy_settings(_db(privacy__export_retention_hours="700"))
    assert current.get(d.PRIVACY_EXPORT_RETENTION_HOURS_KEY) == 72
    assert current.get(privacy_constants.PRIVACY_GENDER_INFERENCE_KEY) is False


def test_a_write_outside_the_bound_is_a_409_naming_the_key_and_reason():
    bounds = PrivacySettingsBounds(
        by_key={d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY: SettingBound(minimum=730, reason="tier")}
    )
    registry.check_bounds({d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY: 730}, bounds)  # inside: no raise
    with pytest.raises(registry.PrivacySettingError) as caught:
        registry.check_bounds({d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY: 365}, bounds)
    assert caught.value.status == 409
    assert caught.value.detail() == {
        "code": "bound_by_platform",
        "key": d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY,
        "reason": "tier",
    }


def _raise(db: Any, org: Any) -> PrivacySettingsBounds:
    raise RuntimeError("tier service down")


@pytest.mark.parametrize("resolver", [_raise, lambda db, org: {"not": "bounds"}])
def test_a_failing_resolver_forces_the_consent_requirements_on_and_nothing_else(resolver):
    set_privacy_settings_bounds_resolver(resolver)
    current = registry.read_privacy_settings(_db(privacy__dsr_response_days="45"))
    assert set(current.bounds.by_key) == set(registry.RESTRICTING_KEYS)
    for key in registry.RESTRICTING_KEYS:
        assert current.get(key) is True
        assert current.bounds.by_key[key].reason == RESOLVER_FAILED_REASON
    assert current.get(d.PRIVACY_DSR_RESPONSE_DAYS_KEY) == 45
    assert current.get(privacy_constants.PRIVACY_GENDER_INFERENCE_KEY) is True
    with pytest.raises(registry.PrivacySettingError):
        registry.check_bounds({d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY: False}, current.bounds)


def test_reset_restores_the_community_resolver():
    set_privacy_settings_bounds_resolver(_raise)
    reset_privacy_settings_bounds_resolver()
    assert registry.read_privacy_settings(_db()).bounds.by_key == {}
