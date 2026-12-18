"""``--with-fast-diarization``: an opt-in overlay that runs speakrs in its ``cuda-fast`` mode (2 s step).

The engine reads the diarization mode only from an operator file (a model table cannot come from
the environment), so the overlay mounts a one-key operator file, as ``--with-engine-sweep`` does
for its own. The default mode stays ``cuda`` everywhere else. Static compose checks plus
``opentr.sh start --dry-run`` from a scratch checkout; nothing starts.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml

from tests.unit.tooling.test_opentr_engine_overlay import DEFAULTS
from tests.unit.tooling.test_opentr_engine_overlay import ROOT
from tests.unit.tooling.test_opentr_engine_overlay import _files
from tests.unit.tooling.test_opentr_engine_overlay import _run
from tests.unit.tooling.test_opentr_engine_overlay import _scratch

pytestmark = pytest.mark.unit

OVERLAY = ROOT / "deploy/compose/dev/docker-compose.engine-fast-diarization.yml"
OPERATOR = ROOT / "engine" / "config" / "operator.fast-diarization.toml"
TABLE = "speakrs-community1"
MODES = ("cuda", "cuda-fast", "cpu")


def test_the_operator_file_sets_the_mode_and_nothing_else() -> None:
    operator = tomllib.loads(OPERATOR.read_text(encoding="utf-8"))
    assert operator == {"models": {TABLE: {"mode": "cuda-fast"}}}


def test_the_mode_is_a_real_engine_mode_and_not_the_default() -> None:
    default = tomllib.loads(DEFAULTS.read_text(encoding="utf-8"))["models"][TABLE]["mode"]
    chosen = tomllib.loads(OPERATOR.read_text(encoding="utf-8"))["models"][TABLE]["mode"]
    assert default == "cuda", "the default diarization mode must stay cuda"
    assert chosen in MODES and chosen != default
    assert f'#[serde(rename = "{chosen}")]' in _speakrs_mode_enum(), (
        "the engine does not know this mode"
    )


def _speakrs_mode_enum() -> str:
    """The body of the engine's ``SpeakrsMode`` enum, wherever the config crate keeps it.

    Read from the enum itself, not a whole file: another enum (``TextDevice``) also renames a
    variant ``cuda``, and the enum has moved file before (``schema.rs`` to ``models_schema.rs``).
    """
    found = []
    for path in sorted((ROOT / "engine/crates/ot-engine-config/src").rglob("*.rs")):
        source = path.read_text(encoding="utf-8")
        start = source.find("pub enum SpeakrsMode {")
        if start >= 0:
            found.append(source[start : source.index("\n}", start)])
    assert len(found) == 1, f"expected one SpeakrsMode enum in the config crate, found {len(found)}"
    return found[0]


def test_the_overlay_serves_with_that_operator_file_and_mounts_it_read_only() -> None:
    services = yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))["services"]
    assert services.keys() == {"ot-engine"}
    assert services["ot-engine"]["command"] == [
        "serve",
        "--operator-file",
        "/etc/ot-engine/operator.fast-diarization.toml",
    ]
    assert services["ot-engine"]["volumes"] == [
        "./engine/config/operator.fast-diarization.toml:/etc/ot-engine/operator.fast-diarization.toml:ro"
    ]


def test_nothing_that_loads_by_default_mentions_the_overlay() -> None:
    for name in (
        "docker-compose.yml",
        "deploy/compose/docker-compose.engine-gpu.yml",
        "deploy/compose/dev/docker-compose.engine-operator.yml",
    ):
        code = "\n".join(
            line
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "fast-diarization" not in code, name


def test_the_flag_adds_exactly_that_overlay_after_the_engine_gpu_file(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    plain = _files(_run(root, env, "start", "dev", "--gpu-device", "1", "--dry-run").stdout)
    assert "deploy/compose/dev/docker-compose.engine-fast-diarization.yml" not in plain

    out = _run(
        root, env, "start", "dev", "--with-fast-diarization", "--gpu-device", "1", "--dry-run"
    )
    assert out.returncode == 0, out.stdout + out.stderr
    files = _files(out.stdout)
    assert [f for f in files if f not in plain] == [
        "deploy/compose/dev/docker-compose.engine-fast-diarization.yml"
    ]
    assert files.index(
        "deploy/compose/dev/docker-compose.engine-fast-diarization.yml"
    ) > files.index("deploy/compose/docker-compose.engine-gpu.yml")
    assert "cuda-fast" in out.stdout


def test_a_fresh_stack_records_the_overlay_so_every_later_command_sees_it(tmp_path: Path) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    args = ("start", "dev", "--fresh", "ladder", "--port-offset", "730", "--gpu-device", "1")
    plain = _files(_run(root, env, *args, "--dry-run").stdout)
    out = _run(root, env, *args, "--with-fast-diarization", "--dry-run")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "deploy/compose/dev/docker-compose.engine-fast-diarization.yml" not in plain
    assert "deploy/compose/dev/docker-compose.engine-fast-diarization.yml" in out.stdout
    assert [f for f in _files(out.stdout) if f not in plain] == [
        "deploy/compose/dev/docker-compose.engine-fast-diarization.yml"
    ]


def test_it_cannot_be_combined_with_the_sweep_file_which_also_owns_the_operator_file(
    tmp_path: Path,
) -> None:
    root, env = _scratch(tmp_path, nvidia=True)
    out = _run(
        root,
        env,
        "start",
        "dev",
        "--with-fast-diarization",
        "--with-engine-sweep",
        "--gpu-device",
        "1",
        "--dry-run",
    )
    assert out.returncode == 2, out.stdout + out.stderr
    assert "one operator file" in out.stdout + out.stderr
