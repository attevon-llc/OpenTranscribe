"""The settings registry is complete, consistent with its stores, and never seeded by a revision.

* every entry names a real settings field (or one of the two names only the environment holds),
  and its stored key exists in its store;
* every registry key resolves through the one function (``settings_resolver``), in batch and
  alone, to the same answer;
* no Alembic revision seeds a registry key: a seeded default would hide a ``.env`` value
  (contract C8). v503's ``SEEDED_DEFAULTS`` is the list of keys a revision did seed, and stays
  equal to what the tree holds.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest

from app.core.config import settings
from app.models.email_notification_config import EmailNotificationConfig
from app.services.auth.auth_config_keys import CONFIG_CATEGORIES
from app.services.auth.auth_config_keys import SENSITIVE_KEYS
from app.services.auth.auth_config_service import AuthConfigService
from app.services.system.settings_registry import REGISTRY
from app.services.system.settings_registry import SettingStore
from app.services.system.settings_resolver import SettingSource
from app.services.system.settings_resolver import resolve_setting
from app.services.system.settings_resolver import resolve_settings
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"

#: Registry names read straight from the environment, not from a settings field.
ENV_ONLY_NAMES = {"AWS_TRANSCRIBE_BUCKET_OWNER", "GLADIA_API_BASE_URL"}


def _specs(store: SettingStore):
    return [spec for spec in REGISTRY.values() if spec.store is store]


def test_the_registry_holds_every_class_b_name_once():
    assert len(REGISTRY) == 197
    stored = [(s.store, s.key) for s in REGISTRY.values() if s.key is not None]
    assert len(stored) == len(set(stored)), "two names share one stored key"


def test_every_name_is_a_settings_field_or_an_environment_only_name():
    fields = type(settings).model_fields
    not_fields = {name for name in REGISTRY if name not in fields}
    assert not_fields == ENV_ONLY_NAMES


def test_auth_config_entries_match_the_auth_config_tables():
    specs = _specs(SettingStore.AUTH_CONFIG)
    assert len(specs) == 117
    categorised = {key for keys in CONFIG_CATEGORIES.values() for key in keys}
    # password_context_words is resolved by get_effective_config but is in no category yet,
    # so no form saves it (inventory: ENV-2a adds the field).
    assert {s.key for s in specs} - categorised == {"password_context_words"}
    for spec in specs:
        assert AuthConfigService.env_var_for(spec.key) == spec.env_name
        assert spec.sensitive is (spec.key in SENSITIVE_KEYS), spec.env_name


def test_auth_mail_entries_are_columns_of_the_mail_config():
    columns = set(EmailNotificationConfig.__table__.columns.keys())
    specs = _specs(SettingStore.AUTH_MAIL)
    assert {s.env_name for s in specs} == {
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USE_TLS",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM",
    }
    assert all(s.key in columns for s in specs)


def test_only_stored_settings_are_editable():
    assert {s.editable for s in _specs(SettingStore.NONE)} == {False}
    assert all(s.editable and s.key for s in REGISTRY.values() if s.store is not SettingStore.NONE)


def test_every_registry_key_resolves_through_the_one_function(db_session):
    batch = resolve_settings(db_session)

    assert [r.spec.env_name for r in batch] == list(REGISTRY)
    for resolved in batch:
        alone = resolve_setting(db_session, resolved.spec.env_name)
        assert isinstance(resolved.source, SettingSource)
        assert (alone.source, alone.value) == (resolved.source, resolved.value), alone.spec


@functools.cache
def _revision_strings() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """``(file name, source, string constants)`` of every revision but v503."""
    out = []
    for path in sorted(_VERSIONS.glob("v*.py")):
        if path.stem == "v503_settings_registry":
            continue
        source = path.read_text()
        strings = tuple(
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
        out.append((path.name, source, strings))
    return tuple(out)


def _seeding_revisions(system_keys: set[str], auth_keys: set[str]) -> dict[str, list[str]]:
    """``{revision file: [keys]}`` for revisions that insert one of the keys into its table."""
    found: dict[str, list[str]] = {}
    for name, source, strings in _revision_strings():
        keys: set[str] = set()
        if "INSERT INTO system_settings" in source:
            keys |= {k for k in system_keys if any(k in s for s in strings)}
        if "INSERT INTO auth_config" in source:
            keys |= {k for k in auth_keys if any(k in s for s in strings)}
        if keys:
            found[name] = sorted(keys)
    return found


def _seeded_registry_keys() -> dict[str, list[str]]:
    return _seeding_revisions(
        {s.key for s in _specs(SettingStore.SYSTEM_SETTINGS) if s.key},
        {s.key for s in _specs(SettingStore.AUTH_CONFIG) if s.key},
    )


def test_the_seed_scan_finds_a_known_seeding_revision():
    """The control: v150 seeds ``files.retention_days``, so the scan must name it."""
    found = _seeding_revisions({"files.retention_days"}, set())
    assert found == {"v150_add_file_retention_settings.py": ["files.retention_days"]}


def test_no_revision_seeds_a_registry_key():
    assert _seeded_registry_keys() == {}


def test_v503_lists_exactly_the_seeded_registry_keys():
    seeded = {key for keys in _seeded_registry_keys().values() for key in keys}
    module = load_revision_module("v503_settings_registry")
    assert {key for key, _seed, _env in module.SEEDED_DEFAULTS} == seeded
