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

from app.db.schema_detect import ladder
from tests.unit.support import _schema_detection_fake as fake
from tests.unit.support._schema_detection_fake import FakeCatalog
from tests.unit.support._schema_detection_fake import FakeSchema
from tests.unit.support._schema_detection_fake import MissingTableError
from tests.unit.support._schema_detection_fake import detect
from tests.unit.support._schema_detection_fake import state
from tests.unit.tooling.test_schema_detection_ladder import _modern_chain_states

_SCHEMA_DETECT = Path(ladder.__file__).parent


@pytest.fixture
def lite(monkeypatch):
    """v436's probe only runs on lite."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "lite")


@pytest.mark.parametrize("revision", sorted(fake.DATA_REVISIONS))
def test_a_data_probe_is_not_asked_while_its_tables_are_missing(lite, revision):
    """Row markers without their tables must neither raise nor move the stamp."""
    schema = state(markers={("data", revision)})
    assert detect(schema) == "v010_baseline"
    assert not any(call[0] == "has_row" for call in schema.calls)


def test_the_legacy_oidc_key_probe_needs_both_config_tables():
    schema = state({"auth_config"}, {("legacy_oidc_config_keys",)})
    assert detect(schema) == "v080_add_auth_config"


@pytest.mark.parametrize("revision", sorted(fake.DATA_REVISIONS))
def test_the_fake_refuses_a_data_probe_over_a_missing_table(revision):
    """Guard the guard: the fake must raise as Postgres would, or the test above is vacuous."""
    schema = FakeSchema(tables={"user"})
    with pytest.raises(MissingTableError):
        FakeCatalog(schema).has_row(fake.detect_sql(revision))


def test_the_fake_refuses_a_settings_read_without_the_settings_table():
    schema = FakeSchema(tables={"user"})
    with pytest.raises(MissingTableError):
        FakeCatalog(schema).has_setting("ai.summary_enabled")


def test_every_era_is_probed_oldest_first_before_the_first_arm_is_tried(monkeypatch):
    events: list[str] = []
    eras = (
        "legacy",
        "cloud_seams",
        "auth_identity",
        "ingest_tenancy",
        "governance",
        "data_safety",
        "privacy_rights",
    )
    for era in eras:
        module = getattr(ladder, era)

        def spy(*args, _name=era, _original=module.probe, **kwargs):
            events.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, "probe", spy)

    def arm(_facts) -> bool:
        events.append("arm")
        return False

    monkeypatch.setattr(ladder, "LADDER", ((arm, "x"), (arm, "y")))
    schema = state()
    assert detect(schema) == "v010_baseline"
    assert events == [*eras, "arm", "arm"]


def test_a_head_schema_and_an_empty_one_are_asked_the_documented_number_of_probes(lite):
    head = _modern_chain_states()[-1][1]
    detect(head)
    empty = state()
    detect(empty)
    # Eleven table-name questions (user_mfa, organization, ...) are answered from the table
    # list the runner already holds, so they are not catalog calls. v473-v478 each added
    # one constraint marker probe (data_safety.py), v479 two (its review table's CHECK
    # and speaker_profile.voice_state's), v480 one (its table's last CHECK) and v481 one (the
    # licence acceptance CHECK), all asked of every schema. v482 adds one (the playback profile
    # CHECK), v483 two (its dropped columns) plus its saved-settings row where user_setting
    # exists, and v484 one (media_file's asr_task CHECK): a head schema answers five more, an
    # empty one four. v486 asks whether the CPU-Whisper column is still there, and the stored
    # Hugging Face token only where system_settings exists: two more for a head schema, one more
    # for an empty one. v490, v491 and v492 each add one constraint marker probe, and v493 one
    # more (summary_prompt's digest CHECK), v494 one more (media_file's source_kind CHECK) and
    # v495 one more (user_llm_settings.is_enabled), each asked of every schema. v496 asks for its
    # record row only where system_settings exists: one more for a head schema, none for an
    # empty one. v497 asks for its settings row the same way. v498 and v499 (privacy_rights.py)
    # each add one constraint marker probe, asked of every schema; v500 one function probe (the
    # pg_trgm extension), also asked of every schema. v501 keys on the absence of two
    # ``media_file`` indexes (idx_media_file_uuid, ix_media_file_is_quarantined): two more
    # index probes, asked of every schema. v502 asks for its record row
    # (``auth.email_case_normalisation``) only where system_settings exists, the v496 shape:
    # one more for a head schema, none for an empty one. v503 asks for its record row
    # (``settings.registry_seed_check``) the same way: one more for a head schema. v523 asks for
    # its two erasure-ledger indexes (after v505, which asks for one more index in every schema); the second is asked only once the first exists (the ``and``
    # short-circuits), so a head schema gets two more probes and an empty one gets one. v504
    # keys on its email config paging index: one more index probe, asked of every schema. v524
    # keys on ``chat_project.scope_withdrawn_at``: one more column probe, asked of every schema.
    # v525 keys on the takedown status check naming ``removed``: one more constraint probe, and
    # (the ``and`` short-circuits) on ``removed_at`` once that exists: one more column probe for a
    # head schema.
    assert len(head.calls) == 152
    assert len(empty.calls) == 130


def test_the_retired_provider_spelling_survives_in_two_detection_modules_only():
    noun = "key" + "cloak"
    holders = {
        path.name for path in _SCHEMA_DETECT.glob("*.py") if noun in path.read_text().lower()
    }
    assert holders == {"legacy.py", "auth_identity.py"}
