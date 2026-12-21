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
from tests.unit.support._shell_extract import COMMON
from tests.unit.support._shell_extract import DOWNLOADER
from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import run_shell

pytestmark = pytest.mark.unit

MANIFEST = REPO_ROOT / "engine" / "models" / "manifest.toml"
DEFAULT = catalog.DEFAULT_MODEL_ID


def _accepted_names() -> list[str]:
    """The names ``choose_whisper_model`` accepts: the alternatives of its validating case arm."""
    body = extract_function(INSTALLER, "choose_whisper_model")
    arm = re.search(r'case "\$user_model" in\s+([\w.|\s-]+)\)', body)
    assert arm, "choose_whisper_model has no validating case arm"
    return [name.strip() for name in arm.group(1).split("|")]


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


ENV_WRITER = (
    "_sed_env_inplace",
    "_replace_env_value",
    "_append_env_line",
    "_upsert_env",
    "add_chosen_whisper_set",
)
KEY = "OT_ENGINE_OPTIONAL_SETS"


def _installer_shell_options() -> list[str]:
    """The installer's own ``set`` lines, so the step runs under the options it ships with.

    A step that is fine without ``pipefail`` and ``errexit`` can still kill the installer: a missing
    key made a grep-in-a-pipeline fail the assignment and the script exited silently (phase-0
    review B1).
    """
    lines = [
        ln for ln in INSTALLER.read_text().splitlines() if re.match(r"set -[a-z]+( pipefail)?$", ln)
    ]
    assert "set -uo pipefail" in lines
    assert "set -e" in lines
    return lines


def _provision(tmp_path, model: str, dotenv: str = "", env: str = "") -> tuple[str, str]:
    """Run the installer's step in a scratch directory: (the exported value, the generated .env)."""
    (tmp_path / ".env").write_text(dotenv)
    script = "\n".join(
        [
            *_installer_shell_options(),
            *(extract_function(INSTALLER, name) for name in ENV_WRITER),
            f"WHISPER_MODEL={model}",
            *([f"{KEY}={env}"] if env else []),
            "add_chosen_whisper_set",
            f'echo "[${{{KEY}:-}}]"',
        ]
    )
    exported = run_shell(script, cwd=tmp_path)
    return exported, (tmp_path / ".env").read_text()


def test_a_chosen_light_model_is_named_for_the_download_script(tmp_path):
    exported, dotenv = _provision(tmp_path, "small", "WHISPER_MODEL=small\n")
    assert exported == "[whisper-small-native]"
    assert f"{KEY}=whisper-small-native\n" in dotenv
    assert "WHISPER_MODEL=small\n" in dotenv


def test_a_light_model_is_provisioned_when_the_env_file_has_no_set_list(tmp_path):
    """`.env.example` ships the key commented out, so the usual install has no such line."""
    exported, dotenv = _provision(tmp_path, "base", f"WHISPER_MODEL=base\n# {KEY}=\n")
    assert exported == "[whisper-base-native]"
    assert f"{KEY}=whisper-base-native\n" in dotenv


def test_a_chosen_model_is_added_to_the_operators_list(tmp_path):
    _, dotenv = _provision(tmp_path, "medium", f"{KEY}=whisper-large-v3-native\n")
    assert dotenv.count(f"{KEY}=") == 1
    assert f"{KEY}=whisper-large-v3-native,whisper-medium-native\n" in dotenv
    again, dotenv = _provision(tmp_path, "medium", dotenv)
    assert again == "[whisper-large-v3-native,whisper-medium-native]"
    assert dotenv.count("whisper-medium-native") == 1


def test_the_environment_wins_over_the_env_file(tmp_path):
    exported, dotenv = _provision(
        tmp_path, "small", f"{KEY}=whisper-base-native\n", "whisper-tiny-native"
    )
    assert exported == "[whisper-tiny-native,whisper-small-native]"
    assert f"{KEY}=whisper-tiny-native,whisper-small-native\n" in dotenv


def test_the_default_model_and_all_add_nothing(tmp_path):
    assert _provision(tmp_path, DEFAULT, "A=1\n") == ("[]", "A=1\n")
    assert _provision(tmp_path, "small", f"{KEY}=all\n")[1] == f"{KEY}=all\n"


def _download_main(tmp_path, dotenv: str, env: dict[str, str] | None = None) -> str:
    """The value `download_engine_models` sees when download-models.sh runs `main` in a deployment."""
    (tmp_path / ".env").write_text(dotenv)
    script = "\n".join(
        [
            extract_function(COMMON, "read_env_value"),
            *(
                extract_function(DOWNLOADER, name)
                for name in ("env_or_dotenv", "with_chosen_whisper_set", "main")
            ),
            "print_header() { :; }; print_info() { :; }; print_warning() { :; }; print_error() { :; }",
            "show_summary() { :; }; download_nltk_corpora() { :; }; describe_streaming_models() { :; }",
            f'download_engine_models() {{ echo "[${{{KEY}:-}}]"; }}',
            f'REPO_ROOT="{tmp_path}"; MODEL_CACHE_DIR="{tmp_path}"',
            "main",
        ]
    )
    return run_shell(script, env=env, cwd=tmp_path).splitlines()[-1]


def test_the_download_script_reads_the_sets_from_the_env_file(tmp_path):
    assert _download_main(tmp_path, f"{KEY}=whisper-small-native\n") == "[whisper-small-native]"


def test_an_explicit_environment_value_beats_the_env_file_in_the_download_script(tmp_path):
    out = _download_main(tmp_path, f"{KEY}=whisper-small-native\n", {KEY: "whisper-base-native"})
    assert out == "[whisper-base-native]"


@pytest.mark.parametrize(
    ("dotenv", "expected"),
    [
        ("WHISPER_MODEL=medium\n", "[whisper-medium-native]"),
        (
            f"WHISPER_MODEL=medium\n{KEY}=whisper-small-native\n",
            "[whisper-small-native,whisper-medium-native]",
        ),
        (f"WHISPER_MODEL=medium\n{KEY}=whisper-medium-native\n", "[whisper-medium-native]"),
        (f"WHISPER_MODEL=medium\n{KEY}=all\n", "[all]"),
        (f"WHISPER_MODEL={DEFAULT}\n", "[]"),
        ("WHISPER_MODEL=large\n", "[whisper-large-v3-native]"),
    ],
)
def test_the_download_script_fetches_the_model_whisper_model_names(tmp_path, dotenv, expected):
    """D-062 review R2: an upgraded 0.6.x `.env` names WHISPER_MODEL=medium and no set list, so
    `download-models` and `update` left the chosen model out and every file failed."""
    assert _download_main(tmp_path, dotenv) == expected


def test_the_large_alias_provisions_large_v3(tmp_path):
    """``large`` is large-v3 to the app (``local_asr_catalog.ALIASES``); no set is called large."""
    exported, dotenv = _provision(tmp_path, "large", "WHISPER_MODEL=large\n")
    assert exported == "[whisper-large-v3-native]"
    assert f"{KEY}=whisper-large-v3-native\n" in dotenv
