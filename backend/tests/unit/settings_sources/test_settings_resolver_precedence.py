"""One resolver, one order: the database, then ``.env``, then the coded default (D5, contract C8).

One case per store of the registry (``services/system/settings_registry.py``):

* a stored value wins over ``.env``;
* with no stored value, the value ``.env`` set is used (today's getters answer the coded
  default here: ``get_setting(db, "cache.derived_retention_days")`` is ``None`` whatever
  ``DERIVED_CACHE_RETENTION_DAYS`` says, and the new ``search.*`` keys have no reader at all);
* a ``.env`` value wins over a seeded default once v503 has run;
* the coded default applies last.

"Set in ``.env``" is read from the settings sources (``settings_resolver.env_set_names``), never
from the attribute, which cannot tell a ``.env`` value from a default. Needs Postgres.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from app.core.config import settings
from app.models.auth_config import AuthConfig
from app.models.email_notification_config import EmailNotificationConfig
from app.models.system_settings import SystemSettings
from app.services.system import settings_resolver
from app.services.system.settings_resolver import SettingSource
from app.services.system.settings_resolver import resolve_setting
from app.services.system.system_settings_service import set_setting

pytestmark = pytest.mark.unit

_V503 = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "v503_settings_registry.py"


def _v503():
    spec = importlib.util.spec_from_file_location("v503_settings_registry", _V503)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _fresh_env_view():
    settings_resolver.env_set_names.cache_clear()
    yield
    settings_resolver.env_set_names.cache_clear()


def _set_env(monkeypatch, name: str, raw: str, parsed: object) -> None:
    """What a deployment's ``.env`` does: the variable is set and the field holds it."""
    monkeypatch.setenv(name, raw)
    monkeypatch.setattr(settings, name, parsed)
    settings_resolver.env_set_names.cache_clear()


def _unset_env(monkeypatch, name: str) -> None:
    monkeypatch.delenv(name, raising=False)
    settings_resolver.env_set_names.cache_clear()


def _drop_rows(db, *keys: str) -> None:
    db.query(SystemSettings).filter(SystemSettings.key.in_(keys)).delete(synchronize_session=False)
    db.commit()


# --- system_settings store --------------------------------------------------------------------


def test_system_settings_a_stored_value_wins_over_env(db_session, monkeypatch):
    _set_env(monkeypatch, "DERIVED_CACHE_RETENTION_DAYS", "60", 60)
    set_setting(db_session, "cache.derived_retention_days", 3)

    resolved = resolve_setting(db_session, "DERIVED_CACHE_RETENTION_DAYS")

    assert (resolved.value, resolved.source) == (3, SettingSource.DATABASE)


def test_system_settings_env_is_used_when_no_row_exists(db_session, monkeypatch):
    _drop_rows(db_session, "cache.derived_retention_days")
    _set_env(monkeypatch, "DERIVED_CACHE_RETENTION_DAYS", "60", 60)

    resolved = resolve_setting(db_session, "DERIVED_CACHE_RETENTION_DAYS")

    assert (resolved.value, resolved.source) == (60, SettingSource.ENV)


def test_system_settings_the_coded_default_applies_last(db_session, monkeypatch):
    _drop_rows(db_session, "search.rrf_rank_constant")
    _unset_env(monkeypatch, "SEARCH_RRF_RANK_CONSTANT")

    resolved = resolve_setting(db_session, "SEARCH_RRF_RANK_CONSTANT")

    assert resolved.source is SettingSource.DEFAULT
    assert resolved.value == type(settings).model_fields["SEARCH_RRF_RANK_CONSTANT"].default


def test_an_unparseable_stored_value_falls_through_to_env(db_session, monkeypatch):
    _set_env(monkeypatch, "SEARCH_RRF_RANK_CONSTANT", "45", 45)
    set_setting(db_session, "search.rrf_rank_constant", "not-a-number")

    resolved = resolve_setting(db_session, "SEARCH_RRF_RANK_CONSTANT")

    assert (resolved.value, resolved.source) == (45, SettingSource.ENV)


def test_env_wins_over_a_seeded_default_after_v503(db_session, monkeypatch):
    """A row a revision seeded with its default, while ``.env`` says otherwise, is removed."""
    v503 = _v503()
    _drop_rows(db_session, "search.rrf_rank_constant", "search.rrf_window_size")
    db_session.add(SystemSettings(key="search.rrf_rank_constant", value="30"))
    db_session.add(SystemSettings(key="search.rrf_window_size", value="777"))
    db_session.commit()
    _set_env(monkeypatch, "SEARCH_RRF_RANK_CONSTANT", "60", 60)
    _set_env(monkeypatch, "SEARCH_RRF_WINDOW_SIZE", "900", 900)
    before = resolve_setting(db_session, "SEARCH_RRF_RANK_CONSTANT")
    assert before.source is SettingSource.DATABASE  # the seeded row hides .env

    seeds = (
        ("search.rrf_rank_constant", "30", "SEARCH_RRF_RANK_CONSTANT"),
        ("search.rrf_window_size", "500", "SEARCH_RRF_WINDOW_SIZE"),
    )
    cleared = v503.clear_shadowing_seeds(
        db_session.connection(),
        seeds,
        {"SEARCH_RRF_RANK_CONSTANT": "60", "SEARCH_RRF_WINDOW_SIZE": "900"},
    )

    assert cleared == ["search.rrf_rank_constant"]
    after = resolve_setting(db_session, "SEARCH_RRF_RANK_CONSTANT")
    assert (after.value, after.source) == (60, SettingSource.ENV)
    # 777 is not the seeded default: an admin set it, so it stays and still wins.
    kept = resolve_setting(db_session, "SEARCH_RRF_WINDOW_SIZE")
    assert (kept.value, kept.source) == (777, SettingSource.DATABASE)


def test_v503_keeps_a_seeded_row_when_env_is_unset_or_equal(db_session):
    v503 = _v503()
    _drop_rows(db_session, "search.rrf_rank_constant", "search.rrf_window_size")
    db_session.add(SystemSettings(key="search.rrf_rank_constant", value="30"))
    db_session.add(SystemSettings(key="search.rrf_window_size", value="500"))
    db_session.commit()
    seeds = (
        ("search.rrf_rank_constant", "30", "SEARCH_RRF_RANK_CONSTANT"),
        ("search.rrf_window_size", "500", "SEARCH_RRF_WINDOW_SIZE"),
    )

    cleared = v503.clear_shadowing_seeds(
        db_session.connection(), seeds, {"SEARCH_RRF_WINDOW_SIZE": "500"}
    )

    assert cleared == []


# --- auth_config store ------------------------------------------------------------------------


def _auth_row(db, key: str, value: str, category: str, data_type: str) -> None:
    db.query(AuthConfig).filter(AuthConfig.config_key == key).delete(synchronize_session=False)
    db.add(AuthConfig(config_key=key, config_value=value, category=category, data_type=data_type))
    db.commit()


def test_auth_config_a_stored_value_wins_over_env(db_session, monkeypatch):
    _set_env(monkeypatch, "LDAP_PORT", "1389", 1389)
    _auth_row(db_session, "ldap_port", "636", "ldap", "int")

    resolved = resolve_setting(db_session, "LDAP_PORT")

    assert (resolved.value, resolved.source) == (636, SettingSource.DATABASE)


def test_auth_config_a_stored_false_wins_over_an_env_true(db_session, monkeypatch):
    """The reverse order (F2 of the inventory) let a ``.env`` true override a database false."""
    _set_env(monkeypatch, "MFA_ENABLED", "true", True)
    _auth_row(db_session, "mfa_enabled", "false", "mfa", "bool")

    resolved = resolve_setting(db_session, "MFA_ENABLED")

    assert (resolved.value, resolved.source) == (False, SettingSource.DATABASE)


def test_auth_config_env_then_default(db_session, monkeypatch):
    db_session.query(AuthConfig).filter(AuthConfig.config_key == "ldap_port").delete(
        synchronize_session=False
    )
    db_session.commit()
    _set_env(monkeypatch, "LDAP_PORT", "1389", 1389)
    assert resolve_setting(db_session, "LDAP_PORT").source is SettingSource.ENV
    assert resolve_setting(db_session, "LDAP_PORT").value == 1389

    _unset_env(monkeypatch, "LDAP_PORT")
    resolved = resolve_setting(db_session, "LDAP_PORT")
    assert resolved.source is SettingSource.DEFAULT


# --- auth_mail store --------------------------------------------------------------------------


def test_auth_mail_a_designated_config_wins_over_env_smtp(db_session, monkeypatch):
    _set_env(monkeypatch, "SMTP_HOST", "env.example.org", "env.example.org")
    config = EmailNotificationConfig(name="auth", provider="smtp", smtp_host="db.example.org")
    db_session.add(config)
    db_session.commit()
    set_setting(db_session, "email.auth_config_uuid", str(config.uuid))

    resolved = resolve_setting(db_session, "SMTP_HOST")

    assert (resolved.value, resolved.source) == ("db.example.org", SettingSource.DATABASE)


def test_auth_mail_env_when_nothing_is_designated(db_session, monkeypatch):
    _drop_rows(db_session, "email.auth_config_uuid")
    _set_env(monkeypatch, "SMTP_HOST", "env.example.org", "env.example.org")

    resolved = resolve_setting(db_session, "SMTP_HOST")

    assert (resolved.value, resolved.source) == ("env.example.org", SettingSource.ENV)


# --- no store (provider defaults) -------------------------------------------------------------


def test_no_store_env_then_default(db_session, monkeypatch):
    _set_env(monkeypatch, "OPENAI_MODEL_NAME", "gpt-test", "gpt-test")
    resolved = resolve_setting(db_session, "OPENAI_MODEL_NAME")
    assert (resolved.value, resolved.source) == ("gpt-test", SettingSource.ENV)

    _unset_env(monkeypatch, "OPENAI_MODEL_NAME")
    assert resolve_setting(db_session, "OPENAI_MODEL_NAME").source is SettingSource.DEFAULT


def test_a_name_only_the_environment_holds_resolves_from_it(db_session, monkeypatch):
    """``GLADIA_API_BASE_URL`` is no settings field; the resolver reads the variable itself."""
    monkeypatch.setenv("GLADIA_API_BASE_URL", "http://mock-asr:9000")
    settings_resolver.env_set_names.cache_clear()
    resolved = resolve_setting(db_session, "GLADIA_API_BASE_URL")
    assert (resolved.value, resolved.source) == ("http://mock-asr:9000", SettingSource.ENV)

    _unset_env(monkeypatch, "GLADIA_API_BASE_URL")
    resolved = resolve_setting(db_session, "GLADIA_API_BASE_URL")
    assert (resolved.value, resolved.source) == ("", SettingSource.DEFAULT)


def test_a_derived_default_is_not_reported_as_set_in_env(db_session, monkeypatch):
    """``PKI_REVOCATION_SOFT_FAIL`` is assigned by a validator, which puts it in
    ``model_fields_set``; it was not set in ``.env``, so the source is the default."""
    _unset_env(monkeypatch, "PKI_REVOCATION_SOFT_FAIL")
    db_session.query(AuthConfig).filter(AuthConfig.config_key == "pki_revocation_soft_fail").delete(
        synchronize_session=False
    )
    db_session.commit()
    assert "PKI_REVOCATION_SOFT_FAIL" in settings.model_fields_set

    resolved = resolve_setting(db_session, "PKI_REVOCATION_SOFT_FAIL")

    assert resolved.source is SettingSource.DEFAULT
