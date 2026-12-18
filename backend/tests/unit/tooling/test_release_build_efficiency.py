"""Guards for the release/build script efficiency changes (v0.7.0 lane dkc).

Each test fails against the previous behaviour: a global ``docker buildx use``, serial prod image
builds that stop at the first failure, a stop path that leaks anonymous volumes (or could delete
named ones), a fixed ``sleep 5`` in the auth e2e runner, ``cache-to mode=max`` in the PR scan.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # runs the repo's own shell functions against a fake docker  # nosec B404
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import dispatch_arm
from tests.unit.tooling._opentr_source import opentr_module_for
from tests.unit.tooling._opentr_source import opentr_text

ROOT = Path(__file__).resolve().parents[4]
OPENTR = ROOT / "opentr.sh"
PROD_IMAGES = ROOT / "scripts" / "lib" / "prod-images.sh"
BUILDER_LIB = ROOT / "scripts" / "lib" / "builder-select.sh"
BUILD_PUSH = ROOT / "scripts" / "build" / "docker-build-push.sh"
BUILD_STAGE = ROOT / "scripts" / "release" / "40-build.sh"


def _fn(path: Path, name: str) -> str:
    """Source text of one top-level shell function."""
    text = path.read_text()
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert match, f"{name} not found in {path}"
    return match.group(0)


def _bash(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # fixed argv  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=ROOT,
    )


def _code_lines(path: Path) -> list[str]:
    return [ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith("#")]


@pytest.mark.unit
@pytest.mark.parametrize("path", [BUILD_PUSH, BUILD_STAGE, BUILDER_LIB])
def test_no_global_builder_switch_in_build_scripts(path):
    offenders = [ln for ln in _code_lines(path) if re.search(r"buildx (use|create .*--use)\b", ln)]
    assert offenders == []


@pytest.mark.unit
def test_builder_is_scoped_to_the_process():
    code = "\n".join(_code_lines(BUILDER_LIB))
    assert "export BUILDX_BUILDER=" in code
    assert 'export BUILDX_BUILDER="${LOCAL_LOAD_BUILDER:-default}"' in code


@pytest.mark.unit
def test_host_arch_only_detection():
    script = (
        _fn(BUILDER_LIB, "targets_host_arch_only")
        + "\ndocker() { echo linux/amd64; }\n"
        + 'effective_platforms_for_target() { echo "$FAKE_PLATFORMS"; }\n'
        + "BUILD_TARGET=all\nif targets_host_arch_only; then echo HOST; else echo OTHER; fi\n"
    )
    assert "HOST" in _bash("FAKE_PLATFORMS=',linux/amd64,linux/amd64'\n" + script).stdout
    assert "OTHER" in _bash("FAKE_PLATFORMS=',linux/amd64,linux/arm64'\n" + script).stdout


def _prod_build_driver(failing: str, stub_dir: Path) -> str:
    """Run the real build_prod_images with `docker` stubbed twice: as a shell function for the
    builds it runs itself, and on PATH for scripts/engine/engine-image-build.sh, a child process that
    cannot see the function (and must never reach the real daemon from a unit test)."""
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / "docker"
    real = shutil.which("docker")
    # `buildx version` and `bake --print` read the component table from the Bake file: real docker,
    # no daemon, not counted as a build.
    stub.write_text(
        "#!/bin/bash\n"
        f'case "$*" in "buildx version"|"buildx bake -f "*" --print") exec "{real}" "$@" ;; esac\n'
        'case "$*" in version*) echo linux/amd64; exit 0 ;; esac\n'
        'echo "BUILD $*" >> "$CALLS"\n'
        f'case "$*" in *{failing}*) exit 1 ;; esac\nexit 0\n'
    )
    stub.chmod(0o755)
    return (
        _fn(PROD_IMAGES, "build_prod_images")
        + f"""
export PATH="{stub_dir}:$PATH" CALLS
unset ENGINE_PATCH_SCRIPTRS ENGINE_PATCH_SPEAKRS
APP_VERSION=1 GIT_SHA=x
docker() {{ "{stub}" "$@"; }}
( build_prod_images )
echo "RC=$?"
"""
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "failing",
    ["--load", "engine/Dockerfile.prod"],
)
def test_prod_builds_run_bake_and_engine_and_any_failure_fails_the_function(failing, tmp_path):
    calls = tmp_path / "calls"
    proc = _bash(f'CALLS="{calls}"\n' + _prod_build_driver(failing, tmp_path / "bin"))
    assert "RC=1" in proc.stdout, proc.stdout + proc.stderr
    # one failure must not stop the other build: one bake call (backend, frontend, docs) + the engine
    assert len(calls.read_text().splitlines()) == 2


@pytest.mark.unit
def test_prod_builds_all_succeed(tmp_path):
    calls = tmp_path / "calls"
    proc = _bash(f'CALLS="{calls}"\n' + _prod_build_driver("NOPE_NEVER", tmp_path / "bin"))
    assert "RC=0" in proc.stdout, proc.stdout + proc.stderr
    built = calls.read_text().splitlines()
    assert len(built) == 2
    bake = next(b for b in built if "buildx bake" in b)
    for image in ("backend", "frontend", "docs"):
        assert f"{image}.tags=davidamacey/opentranscribe-{image}:" in bake
    assert any("engine/Dockerfile.prod" in b and "opentranscribe-engine:" in b for b in built)


@pytest.mark.unit
def test_prod_builds_are_concurrent():
    body = _fn(PROD_IMAGES, "build_prod_images")
    # Two background jobs: one `bake` call (it builds backend, frontend and docs concurrently by
    # design, https://docs.docker.com/build/bake/) and the engine build; indentation is shfmt's.
    assert len(re.findall(r'&\n\s*pids\+=\("\$!"\)', body)) == 2
    assert 'wait "${pids[0]}"' in body and 'wait "${pids[1]}"' in body


@pytest.mark.unit
@pytest.mark.parametrize(("sub", "expect_call"), [("down", True), ("logs", False), ("up", False)])
def test_anonymous_volume_removal_only_on_down(sub, expect_call, tmp_path):
    calls = tmp_path / "calls"
    proc = _bash(
        _fn(opentr_module_for("ot_rm_anonymous_volumes"), "ot_rm_anonymous_volumes")
        + f'\ndocker() {{ echo "$*" >> "{calls}"; }}\n'
        + f"ot_rm_anonymous_volumes {sub} -f a.yml -f b.yml\n"
    )
    assert proc.returncode == 0, proc.stderr
    if expect_call:
        assert calls.read_text().strip() == "compose -f a.yml -f b.yml rm -fsv"
    else:
        assert not calls.exists()


@pytest.mark.unit
def test_stop_paths_never_delete_named_volumes():
    for name in ("stop_all_containers", "fresh_stop"):
        body = _fn(opentr_module_for(name), name)
        assert "ot_rm_anonymous_volumes" in body, name
        assert not re.search(r"docker compose[^\n]*\bdown\b[^\n]*(\s-v\b|--volumes)", body), name
    helper = _fn(opentr_module_for("ot_rm_anonymous_volumes"), "ot_rm_anonymous_volumes")
    assert "rm -fsv" in helper
    assert "down" not in helper.replace('"$sub" = "down"', "")
    # the plain `stop` command passes `down` alone, never `down -v`
    stop_branch = dispatch_arm("stop")
    assert "stop_all_containers down\n" in stop_branch
    assert "down -v" not in stop_branch


@pytest.mark.unit
def test_dev_only_attestation_opt_out():
    assert "export BUILDX_NO_DEFAULT_ATTESTATIONS=1" in opentr_text()
    block = re.search(
        r'if \[ "\$ENVIRONMENT" = "dev" \]; then\n\s+export BUILDX_NO_DEFAULT_ATTESTATIONS=1',
        opentr_text(),
    )
    assert block, "must be guarded by ENVIRONMENT=dev"
    for path in (BUILD_PUSH, BUILD_STAGE, BUILDER_LIB):
        assert "BUILDX_NO_DEFAULT_ATTESTATIONS" not in path.read_text()


@pytest.mark.unit
def test_auth_e2e_polls_instead_of_sleeping():
    text = (ROOT / "scripts" / "test" / "run-auth-e2e.sh").read_text()
    assert "sleep 5" not in text
    assert re.search(r"wait_for_http \"[^\"]*openid-configuration\" 60 ", text)


@pytest.mark.unit
def test_release_build_logs_per_leg_timestamps_and_keeps_failure_closed():
    text = BUILD_STAGE.read_text()
    assert "build leg ${component} ${platform} start" in text
    assert "duration_s=" in text
    assert "record every-declared-leg-built fail" in text
    # the concurrent remote chain is opt-in, default off
    assert 'OT_BUILD_REMOTE_CONCURRENT:-false}" == "true"' in text


@pytest.mark.unit
def test_ci_cache_changes():
    scan = (ROOT / ".github/workflows/security-scan.yml").read_text()
    # The scan builds each image with the release build script in local mode (--load, no cache
    # export); a GitHub cache export, if one comes back, stays mode=min: mode=max uploads every
    # intermediate layer of the multi-GB images.
    assert "mode=max" not in scan
    assert scan.count("cache-to:") == scan.count("cache-to: type=gha,mode=min")
    joined = re.sub(r"\\\n\s*", " ", scan)
    assert re.search(
        r'BUILD_MODE=local [^\n]*\./scripts/build/docker-build-push\.sh "\$COMPONENT"', joined
    ), "the scan no longer builds through the release build script in local mode"
    pre = (ROOT / ".github/workflows/pre-commit.yml").read_text()
    assert "path: frontend/static/ffmpeg" in pre
    assert "hashFiles('frontend/ffmpeg-wasm-build/**'" in pre
