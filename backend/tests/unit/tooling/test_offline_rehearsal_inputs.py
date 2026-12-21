"""Scenario O runs the release's own images, offline, and can log in (D-053, W2 to W4).

The real ``test-offline-install.sh`` is sourced from a scratch tree whose package builder is a stub
that logs the environment it was started with, against a fake ``docker`` that records each helper
container's arguments and script. Nothing is built, loaded or started.

* W2: nothing set ``OT_IMAGE_TAG``, so the package saved and ran ``:latest`` (a November backend), not
  the images under test.
* W3: ``INCLUDE_PASSWORD_BLOCKLIST`` defaults to true: about a million requests to the internet for
  hours, beyond the leg's 7200 s timeout and against the no-internet-before-publish rule.
* W4: the hardened offline install has an empty ``INITIAL_ADMIN_PASSWORD``, so the backend generated a
  random admin password and the scenario's ``password`` login failed.
"""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import extract_function

REPO_ROOT = Path(__file__).resolve().parents[4]

#: The package builder stand-in: logs what the rehearsal hands it, builds nothing.
STREAMING_SETS = ("nemotron-speech-streaming-en-0_6b", "nemotron-3_5-asr-streaming-0_6b")
_PINNED = tomllib.loads((REPO_ROOT / "engine/models/manifest.toml").read_text(encoding="utf-8"))
#: Each set's weights, at the revision the manifest pins.
WEIGHTS = {
    name: f"{name}/{_PINNED['sets'][name]['revision']}/model.safetensors" for name in STREAMING_SETS
}

_BUILD_STUB = """#!/bin/bash
{ echo "blocklist=${INCLUDE_PASSWORD_BLOCKLIST:-<unset>}"; echo "tag=${OT_IMAGE_TAG:-<unset>}"; \
  echo "args=$*"; echo "whisper=${WHISPER_MODEL:-<unset>}"; \
  echo "optional=${OT_ENGINE_OPTIONAL_SETS:-<unset>}"; echo "int8=${OT_ENGINE_INT8_MODELS:-<unset>}"; \
  echo "streaming=${OT_ENGINE_STREAMING_MODELS:-<unset>}"; echo "hub=${HF_ENDPOINT:-<unset>}"; \
  echo "device=${DEPLOYMENT_MODE:-}/${FORCE_CPU_MODE:-}/${DETECTED_DEVICE:-}"; \
  for f in "$MODEL_CACHE_DIR"/engine/*/*/model.safetensors; do echo "seeded=${f#"$MODEL_CACHE_DIR"/engine/}"; done; \
  } > "$BUILD_LOG"
"""

#: Records each `docker run`: its argv on one line, its `bash -c` script in run-<n>.sh and the
#: INITIAL_ADMIN_PASSWORD its environment carried (what `-e INITIAL_ADMIN_PASSWORD` hands on).
_DOCKER = """#!/bin/bash
echo "$*" >> "$DOCKER_LOG"
if [ "$1" = run ]; then
  n=$(ls "$DOCKER_RUNS" | wc -l)
  printf '%s' "${@: -1}" > "$DOCKER_RUNS/run-$n.sh"
  printf '%s' "${INITIAL_ADMIN_PASSWORD:-}" > "$DOCKER_ENV/env-$n"
fi
exit 0
"""


def _scratch(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    tests_dir = repo / "scripts" / "release-tests"
    tests_dir.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts/release-tests/test-offline-install.sh", tests_dir)
    (tests_dir / "lib").symlink_to(REPO_ROOT / "scripts/release-tests/lib")
    (repo / "scripts" / "lib").symlink_to(REPO_ROOT / "scripts/lib")
    (repo / "engine").symlink_to(REPO_ROOT / "engine")
    build = repo / "scripts" / "build" / "build-offline-package.sh"
    build.parent.mkdir()
    build.write_text(_BUILD_STUB)
    build.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    runs = tmp_path / "runs"
    test_root = runs / "ot-reltest-o-unit"
    (test_root / "install").mkdir(parents=True)
    (tmp_path / "docker-runs").mkdir()
    (tmp_path / "docker-env").mkdir()
    for name in STREAMING_SETS:
        weights = tmp_path / "cache" / "engine" / WEIGHTS[name]
        weights.parent.mkdir(parents=True)
        weights.write_text("weights")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OT_TEST_RUNS_DIR": str(runs),
        "TEST_ROOT": str(test_root),
        "GR_OWNERS_DIR": str(tmp_path / "owners"),
        "GR_OWNED_STAMP": str(tmp_path / "owned-stamp"),
        "GR_REPO_ROOT": str(repo),
        "OT_RELEASE_TEST_YES": "1",
        "BUILD_LOG": str(tmp_path / "build.log"),
        "DOCKER_LOG": str(tmp_path / "docker.log"),
        "DOCKER_RUNS": str(tmp_path / "docker-runs"),
        "DOCKER_ENV": str(tmp_path / "docker-env"),
        "OFFLINE_MODEL_CACHE_SOURCE": str(tmp_path / "cache"),
        # This host's real caches must never stand in for the scratch ones.
        "MC_LIVE_CACHE_DIR": str(tmp_path / "live-cache"),
        "OT_SHARED_MODEL_CACHE": str(tmp_path / "shared-cache"),
    }
    return repo, env


def _run(repo: Path, env: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'source "{repo}/scripts/release-tests/test-offline-install.sh"; '
        "oi_compose_plugin() { echo /bin/true; }; "
        f"{body}"
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )


@pytest.mark.unit
def test_the_package_build_gets_the_release_tag(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    proc = _run(repo, {**env, "OT_IMAGE_TAG": "v9.9.9"}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "tag=v9.9.9" in build, build


@pytest.mark.unit
def test_the_package_build_skips_the_breached_password_list(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    env = {**env, "OT_IMAGE_TAG": "v9.9.9", "INCLUDE_PASSWORD_BLOCKLIST": "true"}
    proc = _run(repo, env, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "blocklist=false" in build, build


@pytest.mark.unit
def test_the_package_build_pins_the_scenarios_models_over_the_hosts_env_file(
    tmp_path: Path,
) -> None:
    """Pre-flight R3: download-models.sh, which the build runs, reads .env for each of these when
    it is empty, so O's package depended on this machine's settings. Every one arrives set."""
    repo, env = _scratch(tmp_path)
    proc = _run(repo, {**env, "OT_IMAGE_TAG": "v9.9.9"}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "whisper=large-v3-turbo" in build, build
    assert "optional=none" in build, build
    assert "int8=none" in build, build


@pytest.mark.unit
def test_an_optional_set_the_operator_exported_still_reaches_the_package_build(
    tmp_path: Path,
) -> None:
    repo, env = _scratch(tmp_path)
    env = {**env, "OT_IMAGE_TAG": "v9.9.9", "OT_ENGINE_OPTIONAL_SETS": "whisper-tiny-native"}
    proc = _run(repo, env, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "optional=whisper-tiny-native" in (tmp_path / "build.log").read_text().splitlines()


@pytest.mark.unit
@pytest.mark.parametrize("tag", ["", "latest"])
def test_a_build_without_the_release_tag_is_refused_before_building(
    tmp_path: Path, tag: str
) -> None:
    repo, env = _scratch(tmp_path)
    proc = _run(repo, {**env, "OT_IMAGE_TAG": tag}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode != 0, proc.stdout
    assert not (tmp_path / "build.log").exists(), "the package was built from :latest"
    assert "OT_IMAGE_TAG" in proc.stdout + proc.stderr


@pytest.mark.unit
def test_the_package_build_keeps_the_system_tools_and_never_tunes_the_gpu(tmp_path: Path) -> None:
    """On a host whose ``nvidia-smi`` is in ``/usr/bin``, hiding it by dropping its ``PATH``
    directory also dropped ``dirname`` and the build died at its first line. Here ``nvidia-smi``
    shares the only directory with ``dirname``, and the real tuning step runs inside the build."""
    repo, env = _scratch(tmp_path)
    bin_dir = tmp_path / "bin"
    for tool in ("awk", "bash", "cp", "date", "dirname", "ls", "mkdir", "tee", "timeout"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    smi = bin_dir / "nvidia-smi"
    smi.write_text("#!/bin/bash\nexit 0\n")
    smi.chmod(0o755)
    tune = extract_function(REPO_ROOT / "scripts/ops/download-models.sh", "tune_engine_diar")
    (repo / "scripts" / "build" / "build-offline-package.sh").write_text(
        "#!/bin/bash\nset -e\n"
        'here="$(dirname "$0")"\n'
        'echo "here=$here" > "$BUILD_LOG"\n'
        "print_info() { :; }\nprint_warning() { :; }\n"
        f'{tune}\ntune_engine_diar img "$MODEL_CACHE_DIR/engine"\n'
    )
    env = {**env, "PATH": str(bin_dir), "OT_IMAGE_TAG": "v9.9.9"}
    proc = _run(repo, env, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "build.log").read_text().startswith("here="), "the build did not run"
    docker_log = tmp_path / "docker.log"
    calls = docker_log.read_text() if docker_log.exists() else ""
    assert "models tune" not in calls, calls


@pytest.mark.unit
def test_the_package_is_built_with_the_streaming_sets_and_downloads_nothing(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    env = {
        **env,
        "OT_IMAGE_TAG": "v9.9.9",
        "OT_ENGINE_STREAMING_MODELS": "false",
        "FORCE_CPU_MODE": "true",
    }
    proc = _run(repo, env, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "streaming=true" in build, build
    assert "device=full/false/cuda" in build, build
    assert "hub=http://127.0.0.1:9" in build, build
    for name in STREAMING_SETS:
        assert f"seeded={WEIGHTS[name]}" in build, build


@pytest.mark.unit
def test_a_seed_without_the_streaming_sets_takes_them_from_the_hosts_cache(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    (tmp_path / "cache").rename(tmp_path / "live-cache")
    (tmp_path / "cache").mkdir()
    proc = _run(repo, {**env, "OT_IMAGE_TAG": "v9.9.9"}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text()
    assert f"seeded={WEIGHTS[STREAMING_SETS[1]]}" in build, build
    linked = Path(env["TEST_ROOT"]) / "models/engine" / WEIGHTS[STREAMING_SETS[1]]
    assert linked.stat().st_nlink == 2, "a multi-gigabyte set was copied, not linked"


@pytest.mark.unit
def test_no_local_streaming_sets_fails_before_the_build(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    shutil.rmtree(tmp_path / "cache" / "engine" / STREAMING_SETS[0])
    proc = _run(repo, {**env, "OT_IMAGE_TAG": "v9.9.9"}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode != 0, proc.stdout
    assert not (tmp_path / "build.log").exists(), "the build would have downloaded them"
    assert "streaming sets" in proc.stdout + proc.stderr


@pytest.mark.unit
def test_a_package_without_the_streaming_sets_fails_the_scenario(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    package = tmp_path / "package"
    (package / "models" / "engine").mkdir(parents=True)
    proc = _run(
        repo,
        env,
        f'as_record() {{ echo "$1|$2|${{3:-}}"; }}; oi_check_streaming_sets "{package}"',
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.startswith("FAIL|the package carries the NVIDIA streaming models|")
    assert STREAMING_SETS[0] in proc.stdout


def _start_stack(tmp_path: Path, repo: Path, env: dict[str, str], body: str = "") -> str:
    proc = _run(
        repo,
        {**env, "FRONTEND_PORT": "7473", "OT_IMAGE_TAG": "v9.9.9"},
        f'{body} phase_04_start_internal_stack; echo "pw=$(oi_admin_password)"',
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.rsplit("pw=", 1)[1].strip()


@pytest.mark.unit
def test_the_offline_stack_is_seeded_with_a_generated_admin_password(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    password = _start_stack(tmp_path, repo, env)
    assert len(password) >= 24 and password != "password", "not a generated credential"
    stored = Path(env["TEST_ROOT"]) / ".admin-password"
    assert stored.read_text().strip() == password
    assert oct(stored.stat().st_mode & 0o777) == "0o600"
    assert password not in (tmp_path / "docker.log").read_text(), (
        "the password was on a command line"
    )
    assert _start_stack(tmp_path, repo, env) == password, (
        "a resumed run must log in with the same one"
    )


@pytest.mark.unit
def test_the_helper_writes_the_bootstrap_admin_into_env_before_compose_up(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    password = _start_stack(tmp_path, repo, env)
    calls = (tmp_path / "docker.log").read_text().splitlines()
    runs = sorted(
        (tmp_path / "docker-runs").iterdir(), key=lambda r: int(r.stem.removeprefix("run-"))
    )
    admin = [i for i, r in enumerate(runs) if "INITIAL_ADMIN_PASSWORD" in r.read_text()]
    up = [i for i, r in enumerate(runs) if "up -d --pull never" in r.read_text()]
    assert admin and up and admin[0] < up[0], [r.read_text() for r in runs]
    assert " -e INITIAL_ADMIN_PASSWORD " in f" {calls[admin[0]]} ", calls[admin[0]]
    handed = (
        tmp_path / "docker-env" / f"env-{runs[admin[0]].stem.removeprefix('run-')}"
    ).read_text()
    assert handed == password, "the helper did not get the password by name"
    # Run the helper's script as the helper would, on an installed .env.
    install = Path(env["TEST_ROOT"]) / "install"
    (install / ".env").write_text(
        "INITIAL_ADMIN_EMAIL=admin@example.com\nINITIAL_ADMIN_PASSWORD=\n"
    )
    subprocess.run(
        ["bash", "-c", runs[admin[0]].read_text()],
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "OT_INSTALL_DIR": str(install),
            "INITIAL_ADMIN_EMAIL": "admin@example.com",
            "INITIAL_ADMIN_PASSWORD": password,
        },
        timeout=30,
    )
    lines = (install / ".env").read_text().splitlines()
    assert f"INITIAL_ADMIN_PASSWORD={password}" in lines, lines
    assert lines.count("INITIAL_ADMIN_EMAIL=admin@example.com") == 1, lines


@pytest.mark.unit
def test_login_uses_the_seeded_password(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    password = _start_stack(tmp_path, repo, env)
    proc = _run(
        repo,
        env,
        'ac_login() { printf "%s\\n" "$2" >> "$HOME/login.log"; return 1; }; '
        "oi_use_stack_api() { :; }; phase_06_pipeline",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "login.log").read_text().split() == [password]
