"""``scripts/engine/engine-image-build.sh`` hands patched upstream crates to the image as build contexts.

The script only prints its command under ``--dry-run``, so these tests need no Docker. By
default the image applies the patches committed under ``engine/upstream/patches`` to the crates.io
packages itself, so no host path is involved; a clone named by ``ENGINE_PATCH_<CRATE>`` replaces
them through a named build context, and the image records its branch and commit.
"""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "engine" / "engine-image-build.sh"
DOCKERFILE = REPO_ROOT / "engine" / "docker" / "Dockerfile"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    )
    return done.stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, str]:
    """A throwaway crate repository on branch ``ot/v080-topic``; returns (path, short sha)."""
    repo = tmp_path / "scriptrs"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "ot/v080-topic")
    (repo / "Cargo.toml").write_text('[package]\nname = "scriptrs"\n')
    _git(repo, "add", "Cargo.toml")
    _git(repo, "commit", "-q", "-m", "init")
    return repo, _git(repo, "rev-parse", "--short=12", "HEAD")


def _dry_run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    full = {k: v for k, v in os.environ.items() if not k.startswith("ENGINE_PATCH_")}
    full.update(env)
    return subprocess.run(
        [str(SCRIPT), "--dry-run"], capture_output=True, text=True, env=full, check=False
    )


def test_a_configured_clone_becomes_a_named_context_with_its_revision(
    clone: tuple[Path, str],
) -> None:
    path, sha = clone
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(path), "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode == 0, done.stderr
    assert f"--build-context scriptrs-src={path}" in done.stdout
    assert f"ENGINE_PATCHED_CRATES=scriptrs=ot/v080-topic@{sha}" in done.stdout
    assert "speakrs-src" not in done.stdout


def test_unset_variables_use_no_host_path() -> None:
    """The default build is reproducible anywhere: no clone, wherever one happens to exist."""
    done = _dry_run({})
    assert done.returncode == 0, done.stderr
    assert "--build-context" not in done.stdout
    assert "ENGINE_PATCHED_CRATES=" not in done.stdout


def test_the_dockerfile_applies_the_committed_patches() -> None:
    """Without a build context the build vendors the ledger's patches onto crates.io's package."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "cargo fetch --locked" in text
    assert "xtask -- upstream vendor" in text
    assert "/work/patched/${crate}" in text


def test_empty_variables_build_from_the_committed_patches(clone: tuple[Path, str]) -> None:
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": "", "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode == 0, done.stderr
    assert "--build-context" not in done.stdout
    assert "ENGINE_PATCHED_CRATES=" not in done.stdout


def test_a_dirty_clone_is_recorded_as_dirty(clone: tuple[Path, str]) -> None:
    path, sha = clone
    (path / "Cargo.toml").write_text("changed\n")
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(path), "ENGINE_PATCH_SPEAKRS": ""})
    assert f"scriptrs=ot/v080-topic@{sha}-dirty" in done.stdout


def test_a_configured_path_that_is_not_a_git_clone_is_an_error(tmp_path: Path) -> None:
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(tmp_path), "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode != 0
    assert "not a git clone" in done.stderr


def _script_crates() -> list[str]:
    """The crates the script's ``for crate in ...`` loop offers as build contexts."""
    loop = next(
        line
        for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if line.startswith("for crate in ")
    )
    return loop.removeprefix("for crate in ").removesuffix("; do").split()


def test_every_patchable_crate_has_a_default_stage_in_the_dockerfile() -> None:
    """A build context overrides a stage of the same name, so a missing one must fall back."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    crates = _script_crates()
    assert {"scriptrs", "speakrs", "cudakit"} <= set(crates)
    for crate in crates:
        assert f"FROM scratch AS {crate}-src" in text, crate
        assert f"from={crate}-src" in text, crate
        # the build stage's loop names the crate (`crate:` or `crate:<dir in its clone>`)
        assert f" {crate}:" in text, crate


# --- the image legs (scripts/lib/component-platforms.sh is the single home of the table) ---------

SERVER_TOML = REPO_ROOT / "engine" / "crates" / "ot-engine-server" / "Cargo.toml"
PLATFORMS_SH = REPO_ROOT / "scripts" / "lib" / "component-platforms.sh"


def _table(name: str) -> dict[str, str]:
    """One of the table's associative arrays, read by bash itself, as ``{component: value}``."""
    script = f'source "{PLATFORMS_SH}"; for k in "${{!{name}[@]}}"; do printf "%s=%s\\n" "$k" "${{{name}[$k]}}"; done'
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    return dict(line.split("=", 1) for line in done.stdout.splitlines())


def _component_args(component: str) -> list[str]:
    done = subprocess.run(
        [str(SCRIPT), "--component", component, "--print-build-args"],
        capture_output=True,
        text=True,
        check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("ENGINE_")},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_the_engine_components_are_the_tables_keys() -> None:
    components = set(_table("ENGINE_FEATURES_FOR"))
    assert components == set(_table("ENGINE_TARGET_FOR"))
    assert {
        "engine",
        "engine-lite",
        "engine-rtx40",
        "engine-rtx50",
        "engine-sm90",
        "engine-sm75",
    } == components


@pytest.mark.parametrize("component", sorted(_table("ENGINE_FEATURES_FOR")))
def test_each_component_builds_with_its_tables_features_and_stage(component: str) -> None:
    args = _component_args(component)
    assert f"ENGINE_FEATURES={_table('ENGINE_FEATURES_FOR')[component]}" in args
    assert args[args.index("--target") + 1] == _table("ENGINE_TARGET_FOR")[component]


def test_the_cpu_leg_builds_the_cpu_stage_with_the_cpu_feature_only() -> None:
    args = _component_args("engine-lite")
    assert "ENGINE_FEATURES=cpu" in args
    assert args[args.index("--target") + 1] == "runtime-cpu"


def test_every_leg_has_its_own_cargo_target_cache() -> None:
    ids = [
        next(a for a in _component_args(c) if a.startswith("ENGINE_TARGET_CACHE_ID="))
        for c in sorted(_table("ENGINE_FEATURES_FOR"))
    ]
    assert len(set(ids)) == len(ids), ids


@pytest.mark.parametrize("component", sorted(_table("ENGINE_FEATURES_FOR")))
def test_every_table_feature_exists_in_the_server_crate(component: str) -> None:
    features = tomllib.loads(SERVER_TOML.read_text(encoding="utf-8"))["features"]
    listed = _table("ENGINE_FEATURES_FOR")[component].split(",")
    assert listed
    for feature in listed:
        assert feature in features, f"{component}: ot-engine-server has no feature {feature}"


def test_an_unknown_component_is_refused() -> None:
    done = subprocess.run(
        [str(SCRIPT), "--component", "engine-nope", "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2
    assert "unknown component" in done.stderr


def _stage(text: str, name: str) -> str:
    """The Dockerfile text from ``FROM ... AS <name>`` up to the next ``FROM``."""
    body = text.split(f" AS {name}\n", 1)[1]
    return body.split("\nFROM ", 1)[0]


def test_the_cpu_stage_carries_no_cuda_library_and_the_cuda_stage_does() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "cublas" not in _stage(text, "runtime-base").replace("ldd", "")
    assert "from=cublas" not in _stage(text, "runtime-cpu")
    assert "from=cublas" in _stage(text, "runtime")
    last_from = [ln for ln in text.splitlines() if ln.startswith("FROM ")][-1]
    assert last_from.endswith(" AS runtime"), (
        "a plain `docker build` must still build the CUDA image"
    )
