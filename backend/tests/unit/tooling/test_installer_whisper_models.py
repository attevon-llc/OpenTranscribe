"""The Whisper models setup-opentranscribe.sh offers are the ones the engine serves.

The installer's model prompt is a list of names typed into ``.env`` as ``WHISPER_MODEL``. The
deployment reads that through ``local_asr_catalog.served_model_id``, which maps a name the engine
does not serve to the default model, so a name the catalog does not serve would silently run as
another model. The installer keeps no copy of the catalog: this test reads its accepted names from
the script and checks every one against the catalog and the engine's model manifest.
"""

from __future__ import annotations

import re
import tomllib

import pytest

from app.core import local_asr_catalog as catalog
from tests.unit._shell_extract import INSTALLER
from tests.unit._shell_extract import REPO_ROOT
from tests.unit._shell_extract import extract_function
from tests.unit._shell_extract import run_shell

pytestmark = pytest.mark.unit

MANIFEST = REPO_ROOT / "engine" / "models" / "manifest.toml"
DEFAULT = catalog.DEFAULT_MODEL_ID


def _accepted_names() -> list[str]:
    """The names ``choose_whisper_model`` accepts: the alternatives of its validating case arm."""
    body = extract_function(INSTALLER, "choose_whisper_model")
    arm = re.search(r'case "\$user_model" in\s+([\w.|-]+)\)', body)
    assert arm, "choose_whisper_model has no validating case arm"
    return arm.group(1).split("|")


def _listed_names() -> set[str]:
    """Every model name the installer shows or recommends: the table rows and the recommendations."""
    table = extract_function(INSTALLER, "print_whisper_model_table")
    rows = re.findall(r'echo "  ([\w.-]+)\s+~', table)
    recommended = re.findall(
        r'RECOMMENDED_MODEL="([\w.-]+)"', extract_function(INSTALLER, "recommend_whisper_model")
    )
    return {*rows, *recommended}


def _unserved(names: list[str]) -> list[str]:
    """The names a deployment would not run as themselves."""
    return [n for n in names if catalog.served_model_id(n) != n]


def test_every_model_the_installer_accepts_is_served_as_itself():
    names = _accepted_names()
    assert DEFAULT in names
    assert _unserved(names) == []


def test_every_model_the_installer_shows_or_recommends_can_be_chosen():
    assert _listed_names() <= set(_accepted_names())


def test_a_name_the_catalog_does_not_serve_is_caught():
    assert _unserved(["small", "whisper-small-v9"]) == ["whisper-small-v9"]


def _manifest_sets() -> dict[str, dict]:
    sets: dict[str, dict] = tomllib.loads(MANIFEST.read_text())["sets"]
    return sets


@pytest.mark.parametrize("name", _accepted_names())
def test_every_accepted_model_has_the_engine_set_the_installer_provisions(name):
    entry = catalog.find(name)
    assert entry is not None
    assert f"whisper-{name}" == entry.engine_id
    assert f"{entry.engine_id}-native" in _manifest_sets()


def _provision(model: str, optional: str = "") -> str:
    script = "\n".join(
        [
            extract_function(INSTALLER, "add_chosen_whisper_set"),
            f"WHISPER_MODEL={model}",
            f"OT_ENGINE_OPTIONAL_SETS={optional}",
            "add_chosen_whisper_set",
            'echo "[${OT_ENGINE_OPTIONAL_SETS}]"',
        ]
    )
    return run_shell(script)


def test_a_chosen_light_model_is_named_for_the_download_script():
    assert _provision("small") == "[whisper-small-native]"


def test_a_chosen_model_is_added_to_the_operators_list():
    assert _provision("medium", "whisper-large-v3-native") == (
        "[whisper-large-v3-native,whisper-medium-native]"
    )


def test_the_default_model_and_all_add_nothing():
    assert _provision(DEFAULT) == "[]"
    assert _provision("small", "all") == "[all]"
