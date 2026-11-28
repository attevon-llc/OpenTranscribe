"""Behaviours of schema detection that no other test pins, and that a refactor could lose.

``run_migrations()`` stamps an untracked database at what the ladder returns, so these are
properties of the detection as a whole rather than of one arm:

* a data probe (a row marker) is only asked when every table it reads exists, because Postgres
  would abort the whole detection otherwise, and the fake refuses the unguarded read;
* every era's probes run, oldest era first, before the first arm is tried;
* a head schema and an empty one are asked the same number of questions (only the
  table-guarded ones differ), so a probe cannot silently stop running;
* the retired provider spelling lives in exactly the two modules the naming invariant allows.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import migrations
from app.db.schema_detect import ladder
from tests.unit import _schema_detection_fake as fake
from tests.unit._schema_detection_fake import FakeSchema
from tests.unit._schema_detection_fake import MissingTableError
from tests.unit._schema_detection_fake import detect
from tests.unit._schema_detection_fake import state
from tests.unit.test_schema_detection_ladder import _modern_chain_states

_SCHEMA_DETECT = Path(migrations.__file__).parent / "schema_detect"


@pytest.fixture
def lite(monkeypatch):
    """v436's probe only runs on lite."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "lite")


@pytest.mark.parametrize("revision", sorted(fake.DATA_REVISIONS))
def test_a_data_probe_is_not_asked_while_its_tables_are_missing(lite, revision):
    """Row markers without their tables must neither raise nor move the stamp."""
    schema = state(markers={("data", revision)})
    assert detect(schema) == "v010_baseline"
    assert not any(sql.startswith("SELECT EXISTS(SELECT 1 FROM user_") for sql in schema.queries)


def test_the_legacy_oidc_key_probe_needs_both_config_tables():
    schema = state({"auth_config"}, {("legacy_oidc_config_keys",)})
    assert detect(schema) == "v080_add_auth_config"


@pytest.mark.parametrize("revision", sorted(fake.DATA_REVISIONS))
def test_the_fake_refuses_a_data_probe_over_a_missing_table(revision):
    """Guard the guard: the fake must raise as Postgres would, or the test above is vacuous."""
    schema = FakeSchema(tables={"user"})
    with pytest.raises(MissingTableError):
        schema.answer(fake._detect_sql(revision))


def test_the_fake_refuses_a_settings_read_without_the_settings_table():
    schema = FakeSchema(tables={"user"})
    with pytest.raises(MissingTableError):
        schema.answer(
            "SELECT EXISTS(SELECT 1 FROM system_settings WHERE key = 'ai.summary_enabled')"
        )


def test_every_era_is_probed_oldest_first_before_the_first_arm_is_tried(monkeypatch):
    events: list[str] = []
    eras = ("legacy", "cloud_seams", "auth_identity", "ingest_tenancy", "governance", "data_safety")
    for era in eras:
        module = getattr(ladder, era)

        def spy(*args, _name=era, _original=module.probe, **kwargs):
            events.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, "probe", spy)

    def arm(_facts) -> bool:
        events.append("arm")
        return False

    monkeypatch.setattr(migrations, "LADDER", ((arm, "x"), (arm, "y")))
    schema = state()
    assert detect(schema) == "v010_baseline"
    assert events == [*eras, "arm", "arm"]


def test_a_head_schema_and_an_empty_one_are_asked_the_documented_number_of_probes(lite):
    head = _modern_chain_states()[-1][1]
    detect(head)
    empty = state()
    detect(empty)
    assert len(head.queries) == 124
    assert len(empty.queries) == 110


def test_only_the_native_uuid_probe_is_pinned_to_the_public_schema():
    """Every other probe reads the catalog unscoped (the whole database)."""
    head = _modern_chain_states()[-1][1]
    detect(head)
    scoped = [sql for sql in head.queries if "table_schema" in sql]
    assert len(scoped) == 1
    assert "column_name='uuid'" in scoped[0]


def test_the_retired_provider_spelling_survives_in_two_detection_modules_only():
    noun = "key" + "cloak"
    holders = {
        path.name for path in _SCHEMA_DETECT.glob("*.py") if noun in path.read_text().lower()
    }
    assert holders == {"legacy.py", "auth_identity.py"}
