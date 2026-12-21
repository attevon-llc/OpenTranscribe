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
    arm = re.search(r"\n\s+([a-z0-9.| -]+)\) ;;\n", extract_function(OVERLAY, FN))
    assert arm is not None
    assert {m.strip() for m in arm.group(1).split("|")} == shipped


def _start(tmp_path, model: str, *, downloaded: bool, dotenv: str = "", env: str = "") -> str:
    models = tmp_path / "models" / "engine"
    if downloaded:
        (models / "whisper-native" / f"whisper-{model}" / "rev").mkdir(parents=True)
    (tmp_path / ".env").write_text(f"WHISPER_MODEL={model}\n{dotenv}")
    script = "\n".join(
        [
            "set -euo pipefail",
            extract_function(COMMON, "read_env_value"),
            extract_function(OVERLAY, FN),
            *([f"export OT_ENGINE__GPU__CLASSES='{env}'"] if env else []),
            f'{FN} "{models}" 2>&1',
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
    assert out.splitlines()[-1] == f'[["{cls}"]]'


def test_a_model_that_is_not_downloaded_is_named_and_left_out(tmp_path):
    out = _start(tmp_path, "small", downloaded=False)
    assert "WHISPER_MODEL=small is not downloaded" in out
    assert out.splitlines()[-1] == "[]"


def test_a_model_without_a_class_keeps_the_default_slot(tmp_path):
    assert _start(tmp_path, "medium", downloaded=True).splitlines()[-1] == "[]"


@pytest.mark.parametrize("where", ["env", "dotenv"])
def test_the_operators_own_classes_win(tmp_path, where):
    own = '["vram-4g"]'
    out = _start(
        tmp_path,
        "small",
        downloaded=True,
        env=own if where == "env" else "",
        dotenv=f"OT_ENGINE__GPU__CLASSES='{own}'\n" if where == "dotenv" else "",
    )
    expected = f"[{own}]" if where == "env" else "[]"
    assert out.splitlines()[-1] == expected
