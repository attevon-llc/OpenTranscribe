"""The launchers put the model WHISPER_MODEL names in the engine's Whisper slot (D-062).

The slot is the model the engine keeps loaded and the only one a CPU engine runs. Both launchers
(``./opentr.sh`` through ``scripts/lib/engine-overlay.sh``, and the standalone
``opentranscribe.sh``) map WHISPER_MODEL to the engine's ``light-*`` class for it at start, when
the model is downloaded and the operator named no classes of their own.
"""

from __future__ import annotations

import re
import tomllib

import pytest

from tests.unit.support._shell_extract import COMMON
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import run_shell

pytestmark = pytest.mark.unit

OVERLAY = REPO_ROOT / "scripts" / "lib" / "engine-overlay.sh"
CLASSES = REPO_ROOT / "engine" / "config" / "classes"
FN = "engine_whisper_slot_class"


def test_both_launchers_carry_the_same_mapping():
    assert extract_function(OVERLAY, FN) == extract_function(MANAGER, FN)


def test_the_mapped_models_are_exactly_the_engines_light_classes():
    shipped = set()
    for path in CLASSES.glob("light-*.toml"):
        model = tomllib.loads(path.read_text())["models"]["whisper-large-v3-turbo"]["native"][
            "model"
        ]
        assert path.stem == "light-" + model.removeprefix("whisper-").replace(".", "-")
        shipped.add(model.removeprefix("whisper-"))
    arm = re.search(r"\n\s+(tiny[a-z0-9.| -]+)\) class=", extract_function(OVERLAY, FN))
    assert arm is not None
    assert {m.strip() for m in arm.group(1).split("|")} == shipped


def _marker(models, *sets: str) -> None:
    """An ``engine-provision.json`` that lists ``sets`` as verified, as ``models verify`` writes it."""
    models.mkdir(parents=True, exist_ok=True)
    body = ", ".join(f'"{name}": {{"revision": "r", "files": {{}}}}' for name in sets)
    (models / "engine-provision.json").write_text(f'{{"schema": 1, "sets": {{{body}}}}}')


def _start(
    tmp_path,
    model: str,
    *,
    downloaded: bool,
    dotenv: str = "",
    env: str = "",
    shared: bool = False,
) -> str:
    """Run the mapping; the last line is the exported classes, the lines before it what it printed.

    ``shared``: the set is verified only in the main cache a ``--fresh`` stack links (R3).
    """
    models = tmp_path / "models" / "engine"
    shared_dir = tmp_path / "shared" / "engine"
    _marker(models, "speakrs")
    _marker(shared_dir, "speakrs")
    if downloaded:
        _marker(shared_dir if shared else models, "speakrs", f"whisper-{model}-native")
    (tmp_path / ".env").write_text(f"WHISPER_MODEL={model}\n{dotenv}")
    script = "\n".join(
        [
            "set -euo pipefail",
            extract_function(COMMON, "read_env_value"),
            extract_function(OVERLAY, FN),
            *([f"export OT_ENGINE__GPU__CLASSES='{env}'"] if env else []),
            f'{FN} "{models}" "{shared_dir}" 2>&1',
            'echo "[${OT_ENGINE__GPU__CLASSES:-}]"',
        ]
    )
    return run_shell(script, cwd=tmp_path)


@pytest.mark.parametrize(
    ("model", "cls"),
    [
        ("small", "light-small"),
        ("base.en", "light-base-en"),
        ("distil-large-v3", "light-distil-large-v3"),
    ],
)
def test_a_downloaded_light_model_becomes_the_slot(tmp_path, model, cls):
    out = _start(tmp_path, model, downloaded=True)
    assert out.splitlines() == [
        f"⚙️  engine Whisper slot: {model} (class {cls}, from WHISPER_MODEL)",
        f'[["{cls}"]]',
    ]


def test_a_fresh_stack_finds_the_set_in_the_shared_cache_it_links(tmp_path):
    out = _start(tmp_path, "small", downloaded=True, shared=True)
    assert out.splitlines()[-1] == '[["light-small"]]'
    assert "not downloaded" not in out


@pytest.mark.parametrize("model", ["small", "medium", "large-v3"])
def test_every_missing_whisper_model_is_named_with_its_remedy(tmp_path, model):
    out = _start(tmp_path, model, downloaded=False)
    assert f"WHISPER_MODEL={model} is not downloaded" in out
    assert "download-models" in out and "Model library" in out
    assert out.splitlines()[-1] == "[]"


def test_a_model_folder_with_no_verified_set_does_not_count(tmp_path):
    (tmp_path / "models" / "engine" / "whisper-native" / "whisper-small" / "other-rev").mkdir(
        parents=True
    )
    out = _start(tmp_path, "small", downloaded=False)
    assert "is not downloaded" in out
    assert out.splitlines()[-1] == "[]"


def test_a_downloaded_model_without_a_class_keeps_the_default_slot_quietly(tmp_path):
    assert _start(tmp_path, "medium", downloaded=True).splitlines() == ["[]"]


def test_the_default_model_needs_nothing(tmp_path):
    assert _start(tmp_path, "large-v3-turbo", downloaded=False).splitlines() == ["[]"]


@pytest.mark.parametrize("where", ["env", "dotenv"])
def test_the_operators_own_classes_win(tmp_path, where):
    own = '["vram-4g","light-small"]'
    out = _start(
        tmp_path,
        "small",
        downloaded=True,
        env=own if where == "env" else "",
        dotenv=f"OT_ENGINE__GPU__CLASSES='{own}'\n" if where == "dotenv" else "",
    )
    expected = f"[{own}]" if where == "env" else "[]"
    assert out.splitlines() == [expected]


@pytest.mark.parametrize("own", ['["vram-4g","light-small"]', '["vram-4g"]'])
def test_operator_classes_that_leave_out_the_chosen_model_are_named(tmp_path, own):
    """A2: base would run on demand beside the slot the operator chose, on a 4 GB budget."""
    out = _start(tmp_path, "base", downloaded=True, env=own)
    assert "WHISPER_MODEL=base" in out and "light-base" in out
    assert out.splitlines()[-1] == f"[{own}]"


def test_the_large_alias_is_looked_up_as_large_v3(tmp_path):
    """``large`` is large-v3 to the app; the warning and the lookup name the set that exists."""
    missing = _start(tmp_path, "large", downloaded=False)
    assert "WHISPER_MODEL=large-v3 is not downloaded" in missing
    assert "whisper-large-v3-native" in missing
    _marker(tmp_path / "models" / "engine", "speakrs", "whisper-large-v3-native")
    script = "\n".join(
        [
            "set -euo pipefail",
            extract_function(COMMON, "read_env_value"),
            extract_function(OVERLAY, FN),
            f'{FN} "{tmp_path / "models" / "engine"}" "" 2>&1',
        ]
    )
    assert "not downloaded" not in run_shell(script, cwd=tmp_path)
