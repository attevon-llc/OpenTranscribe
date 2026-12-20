"""The gate's container pytest runtime: scripts/test/gate-container-python.sh + scripts/lib/gate-container.sh.

Every backend pytest phase of run-integration-tests.sh runs inside the stack's own backend image
by default. These tests pin the properties that make that run honest without starting a stack:
the docker argv (addressing, mounts, GPU exposure, no secret values), the build-once skip, the
refusal of a stale base image, and the wiring of every pytest phase through ``$PYTEST_PY``.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
_REPO = _BACKEND.parent
_SHIM = _REPO / "scripts" / "test" / "gate-container-python.sh"
_LIB = _REPO / "scripts" / "lib" / "gate-container.sh"
_GATE = (_REPO / "scripts" / "test" / "run-integration-tests.sh").read_text(encoding="utf-8")
_TAIL = (_REPO / "scripts" / "lib" / "gate-tail-phases.sh").read_text(encoding="utf-8")

_IMAGE = "opentranscribe-backend-test:gate-opentranscribe-backend-latest"


def _dry_run(
    tmp_path: Path, extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    cache = tmp_path / "models"
    for sub in ("huggingface", "torch"):
        (cache / sub).mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "OT_GC_IMAGE": _IMAGE,
        "OT_GC_ROOT": str(_REPO),
        "OT_GC_MODEL_CACHE_DIR": str(cache),
        **(extra or {}),
    }
    return subprocess.run(
        [str(_SHIM), "--dry-run", "-m", "pytest", "tests/unit", "-q"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _argv(proc: subprocess.CompletedProcess[str]) -> list[str]:
    assert proc.returncode == 4, (proc.returncode, proc.stderr)
    words = shlex.split(proc.stdout.strip())
    assert words[:2] == ["docker", "run"], words[:4]
    return words


def _forwarded(words: list[str]) -> set[str]:
    return {words[i + 1] for i, w in enumerate(words) if w == "-e"}


def test_dry_run_never_reads_as_a_pass(tmp_path: Path) -> None:
    proc = _dry_run(tmp_path)
    assert proc.returncode == 4
    assert proc.stdout.startswith("docker run ")


def test_addressing_is_the_hosts_so_conftest_ports_hold(tmp_path: Path) -> None:
    words = _argv(_dry_run(tmp_path))
    assert words[words.index("--network") + 1] == "host"
    assert words[words.index("--pid") + 1] == "host"
    assert words[words.index("-w") + 1] == f"{_REPO}/backend"
    assert words[-6:] == [_IMAGE, "python", "-m", "pytest", "tests/unit", "-q"]


def test_checkout_tmp_and_caches_mount_where_the_code_expects(tmp_path: Path) -> None:
    words = _argv(_dry_run(tmp_path))
    mounts = {w for i, w in enumerate(words) if i and words[i - 1] == "--mount"}
    cache = tmp_path / "models"
    assert f"type=bind,src={_REPO},dst={_REPO}" in mounts
    assert f"type=bind,src={_REPO}/backend,dst=/app" in mounts
    assert "type=bind,src=/tmp,dst=/tmp" in mounts
    assert f"type=bind,src={cache}/huggingface,dst=/home/appuser/.cache/huggingface" in mounts
    # A leftover torch cache from an older install exists on disk but no service reads it.
    assert not any("/torch" in m for m in mounts)
    # An absent cache subdir is NOT mounted: --mount would fail, -v would create a root stub.
    assert not any("nltk_data" in m for m in mounts)
    assert "-v" not in words


def test_a_worktree_env_symlink_resolves_inside_the_container(tmp_path: Path) -> None:
    """conftest reads <checkout>/.env for DB credentials; a worktree's is a symlink to the main
    checkout's, so its target must be mounted at its own path or every DB test fails auth."""
    root, main = tmp_path / "wt", tmp_path / "main"
    (root / "backend").mkdir(parents=True)
    main.mkdir()
    (main / ".env").write_text("", encoding="utf-8")
    (root / ".env").symlink_to(main / ".env")
    words = _argv(_dry_run(tmp_path, {"OT_GC_ROOT": str(root)}))
    assert f"type=bind,src={main}/.env,dst={main}/.env,readonly" in words


def test_a_dangling_or_absent_env_adds_no_mount(tmp_path: Path) -> None:
    root = tmp_path / "wt"
    (root / "backend").mkdir(parents=True)
    (root / ".env").symlink_to(tmp_path / "nowhere" / ".env")
    words = _argv(_dry_run(tmp_path, {"OT_GC_ROOT": str(root)}))
    assert not any(".env" in w for w in words)


def test_a_worktrees_speaker_bank_in_the_main_checkout_is_mounted_read_only(tmp_path: Path):
    """The pinned bank is git-ignored and lives in the MAIN checkout's benchmark/; a gate run from
    a worktree reads it by that absolute path, which the container did not see (4 parity errors)."""
    root, main = tmp_path / "wt", tmp_path / "main"
    (root / "backend").mkdir(parents=True)
    bank = main / "benchmark" / "speaker_bank"
    bank.mkdir(parents=True)
    words = _argv(
        _dry_run(tmp_path, {"OT_GC_ROOT": str(root), "OT_GC_GIT_COMMON_DIR": f"{main}/.git"})
    )
    assert f"type=bind,src={bank},dst={bank},readonly" in words


def test_an_explicit_speaker_bank_root_is_mounted_where_the_tests_read_it(tmp_path: Path):
    root, bank = tmp_path / "wt", tmp_path / "elsewhere" / "bank"
    (root / "backend").mkdir(parents=True)
    bank.mkdir(parents=True)
    words = _argv(_dry_run(tmp_path, {"OT_GC_ROOT": str(root), "OT_SPEAKER_BANK_ROOT": str(bank)}))
    assert f"type=bind,src={bank},dst={bank},readonly" in words


def test_no_speaker_bank_mount_when_there_is_no_bank_or_it_is_inside_the_checkout(tmp_path: Path):
    root, main = tmp_path / "wt", tmp_path / "main"
    (root / "backend").mkdir(parents=True)
    (root / "benchmark" / "speaker_bank").mkdir(parents=True)
    main.mkdir()
    for extra in (
        {"OT_GC_GIT_COMMON_DIR": f"{main}/.git"},
        {"OT_SPEAKER_BANK_ROOT": str(root / "benchmark" / "speaker_bank")},
    ):
        words = _argv(_dry_run(tmp_path, {"OT_GC_ROOT": str(root), **extra}))
        assert not any(w.endswith(",readonly") and "bank" in w for w in words), extra


def test_no_gpu_unless_the_phase_asks(tmp_path: Path) -> None:
    words = _argv(_dry_run(tmp_path))
    assert "--gpus" not in words
    assert "NVIDIA_VISIBLE_DEVICES=void" in _forwarded(words)


def test_gpu_phase_gets_exactly_its_card(tmp_path: Path) -> None:
    words = _argv(_dry_run(tmp_path, {"OT_GC_GPU": "1"}))
    assert words[words.index("--gpus") + 1] == '"device=1"'
    assert "NVIDIA_VISIBLE_DEVICES=void" not in _forwarded(words)


@pytest.mark.parametrize("ids", ["0", "00", "1,0", "all", "1,", "device=1"])
def test_gpu_zero_and_garbage_are_refused(tmp_path: Path, ids: str) -> None:
    proc = _dry_run(tmp_path, {"OT_GC_GPU": ids})
    assert proc.returncode == 2
    assert "never GPU 0" in proc.stderr


def test_environment_is_forwarded_by_name_never_by_value(tmp_path: Path) -> None:
    sentinel = "value-that-must-not-reach-argv"
    proc = _dry_run(tmp_path, {"REDIS_PASSWORD": sentinel, "FIPS_MODE": "true"})
    words = _argv(proc)
    assert sentinel not in proc.stdout
    assert {"REDIS_PASSWORD", "FIPS_MODE"} <= _forwarded(words)


def test_interpreter_and_host_session_variables_stay_out(tmp_path: Path) -> None:
    blocked = {
        "VIRTUAL_ENV": "/x",
        "PYTHONPATH": "/x",
        "CUDA_VISIBLE_DEVICES": "0",
        "HF_HOME": "/x",
        "XDG_RUNTIME_DIR": "/x",
        "LC_ALL": "C",
        "DOCKER_HOST": "tcp://x",
        "CLAUDE_CODE_MESSAGING_TOKEN": "x",
        "GIT_ASKPASS": "/x",
        "VSCODE_IPC_HOOK_CLI": "/x",
        "TMUX_PANE": "%1",
        "NVM_DIR": "/x",
    }
    words = _argv(_dry_run(tmp_path, blocked))
    forwarded = _forwarded(words)
    assert not forwarded & {*blocked, "PATH", "HOME", "OT_GC_IMAGE", "OT_GC_ROOT"}


def test_niceness_becomes_cpu_weight(tmp_path: Path) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "OT_GC_IMAGE": _IMAGE,
        "OT_GC_ROOT": str(_REPO),
        "OT_GC_MODEL_CACHE_DIR": str(tmp_path),
    }
    # `nice -n 10` adds to the niceness this test already runs at (a lane runs it at 19, where
    # the sum clamps), so the expected weight is read from what the shim's own `nice` will see.
    effective = int(
        subprocess.run(
            ["nice", "-n", "10", "nice"], capture_output=True, text=True, check=True, timeout=30
        ).stdout
    )
    proc = subprocess.run(
        ["nice", "-n", "10", str(_SHIM), "--dry-run", "-m", "pytest"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    words = _argv(proc)
    assert words[words.index("--cpu-shares") + 1] == str(1024 * (20 - effective) // 20)


@pytest.mark.parametrize(
    ("argv", "phase"),
    [
        (["tests/", "--junitxml=/tmp/g/unit.xml"], "unit"),
        (["--collect-only", "-q"], "collect"),
        (["tests/unit/tooling/test_schema_drift.py", "-q"], "test_schema_drift"),
    ],
)
def test_container_name_is_deterministic_and_never_a_stack_name(
    tmp_path: Path, argv: list[str], phase: str
) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "OT_GC_IMAGE": _IMAGE,
        "OT_GC_ROOT": str(_REPO),
        "OT_GC_MODEL_CACHE_DIR": str(tmp_path),
        "COMPOSE_PROJECT_NAME": "otfresh-v080w2",
    }
    proc = subprocess.run(
        [str(_SHIM), "--dry-run", "-m", "pytest", *argv],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    words = _argv(proc)
    name = words[words.index("--name") + 1]
    assert re.fullmatch(rf"otgate-otfresh-v080w2-{re.escape(phase)}-\d+", name), name
    assert not name.startswith("otfresh-v080w2-")


def test_unconfigured_shim_refuses(tmp_path: Path) -> None:
    proc = subprocess.run(
        [str(_SHIM), "-m", "pytest"],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "OT_GC_IMAGE is not set" in proc.stderr


# --- scripts/lib/gate-container.sh -----------------------------------------------------------


def _lib(script: str, tmp_path: Path, path_prefix: str = "") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PATH": f"{path_prefix}{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {shlex.quote(str(_LIB))}; {script}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        cwd=tmp_path,
    )


@pytest.mark.parametrize(
    ("ref", "tag"),
    [
        (
            "opentranscribe-backend:latest",
            "opentranscribe-backend-test:gate-opentranscribe-backend-latest",
        ),
        (
            "opentranscribe-backend:otfresh-v080t1",
            "opentranscribe-backend-test:gate-opentranscribe-backend-otfresh-v080t1",
        ),
        (
            "davidamacey/opentranscribe-backend:v0.7.0",
            "opentranscribe-backend-test:gate-opentranscribe-backend-v0.7.0",
        ),
    ],
)
def test_gate_tag_is_derived_from_the_stacks_image(tmp_path: Path, ref: str, tag: str) -> None:
    proc = _lib(f"gc_test_tag {shlex.quote(ref)}", tmp_path)
    assert proc.stdout.strip() == tag, proc.stderr


def _stub_docker(tmp_path: Path, body: str) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "docker"
    stub.write_text(
        f'#!/bin/bash\necho "$*" >> {tmp_path}/docker.calls\n{body}\n', encoding="utf-8"
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return f"{bindir}:"


def _expected_hash(tmp_path: Path) -> str:
    proc = _lib(f"gc_inputs_hash {shlex.quote(str(_REPO))} sha256:base", tmp_path)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_build_is_skipped_when_the_image_carries_this_runs_inputs(tmp_path: Path) -> None:
    want = _expected_hash(tmp_path)
    path = _stub_docker(
        tmp_path, f'case "$*" in *Labels*) echo {want} ;; *) echo sha256:base ;; esac'
    )
    proc = _lib(f"gc_build {shlex.quote(str(_REPO))} base:tag test:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    assert "not rebuilt" in proc.stdout
    assert " build " not in f" {(tmp_path / 'docker.calls').read_text()}"


def test_build_runs_once_against_the_gate_target_when_inputs_changed(tmp_path: Path) -> None:
    path = _stub_docker(
        tmp_path, 'case "$*" in *Labels*) echo stale ;; *) echo sha256:base ;; esac'
    )
    proc = _lib(f"gc_build {shlex.quote(str(_REPO))} base:tag test:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    builds = [
        c for c in (tmp_path / "docker.calls").read_text().splitlines() if c.startswith("build ")
    ]
    assert len(builds) == 1
    assert "--target gate" in builds[0] and "--build-arg BASE_IMAGE=base:tag" in builds[0]
    assert f"--label org.opentranscribe.gate.inputs={_expected_hash(tmp_path)}" in builds[0]


_COMPOSE_LABELS = (
    "com.docker.compose.project\totfresh-v080w2\n"
    "com.docker.compose.service\tbackend\n"
    "com.docker.compose.version\t5.8.1\n"
    "org.opencontainers.image.title\tOpenTranscribe\n"
)


def test_build_blanks_every_compose_label_the_base_inherited(tmp_path: Path) -> None:
    """Compose stamps project/service on the image it builds; FROM inherits them, so without
    this every gate container counted as the stack's `backend` and the stack preflight
    failed every phase with WRONG_PROJECT(21) on the first real container run."""
    listing = tmp_path / "labels.txt"
    listing.write_text(_COMPOSE_LABELS, encoding="utf-8")
    path = _stub_docker(
        tmp_path,
        f'case "$*" in *range*) cat {listing} ;; *Labels*) echo stale ;; *) echo sha256:base ;; esac',
    )
    proc = _lib(f"gc_build {shlex.quote(str(_REPO))} base:tag test:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    build = next(
        c for c in (tmp_path / "docker.calls").read_text().splitlines() if c.startswith("build ")
    )
    for key in ("project", "service", "version"):
        assert f"--label com.docker.compose.{key}= " in build, build
    assert "org.opencontainers.image.title=" not in build


def test_a_gate_image_still_claiming_a_project_is_refused(tmp_path: Path) -> None:
    listing = tmp_path / "labels.txt"
    listing.write_text(_COMPOSE_LABELS, encoding="utf-8")
    path = _stub_docker(tmp_path, f"cat {listing}")
    proc = _lib("gc_assert_not_a_stack_member test:tag", tmp_path, path)
    assert proc.returncode == 1
    assert "com.docker.compose.project" in proc.stderr


def test_blanked_compose_labels_are_not_membership(tmp_path: Path) -> None:
    listing = tmp_path / "labels.txt"
    listing.write_text(
        "com.docker.compose.project\t\ncom.docker.compose.service\t\n", encoding="utf-8"
    )
    path = _stub_docker(tmp_path, f"cat {listing}")
    proc = _lib("gc_assert_not_a_stack_member test:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr


def test_setup_refuses_when_the_built_image_still_claims_the_stack() -> None:
    body = _LIB.read_text(encoding="utf-8")
    m = re.search(r"^gc_setup\(\) \{\n(.*?)^\}\n", body, re.M | re.S)
    assert m
    assert 'gc_assert_not_a_stack_member "$tag" || return 1' in m.group(1)


def test_inputs_hash_moves_with_the_base_image(tmp_path: Path) -> None:
    a = _lib(f"gc_inputs_hash {shlex.quote(str(_REPO))} sha256:a", tmp_path).stdout
    b = _lib(f"gc_inputs_hash {shlex.quote(str(_REPO))} sha256:b", tmp_path).stdout
    assert a.strip() and a != b


def _image_listing(uid: str, reqs_sum: str) -> str:
    return f"printf '%s\\n' {uid} '{reqs_sum}  requirements.txt'"


def test_base_image_with_other_requirements_is_refused(tmp_path: Path) -> None:
    path = _stub_docker(tmp_path, _image_listing(str(os.getuid()), "0" * 64))
    proc = _lib(f"gc_check_base {shlex.quote(str(_REPO))} base:tag", tmp_path, path)
    assert proc.returncode == 1
    assert "ships a different backend/requirements.txt" in proc.stderr


def test_base_image_matching_the_checkout_is_accepted(tmp_path: Path) -> None:
    real = subprocess.run(
        ["sha256sum", str(_BACKEND / "requirements.txt")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()[0]
    path = _stub_docker(tmp_path, _image_listing(str(os.getuid()), real))
    proc = _lib(f"gc_check_base {shlex.quote(str(_REPO))} base:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr


def test_base_image_running_as_another_uid_is_refused(tmp_path: Path) -> None:
    path = _stub_docker(tmp_path, _image_listing(str(os.getuid() + 1), "0" * 64))
    proc = _lib(f"gc_check_base {shlex.quote(str(_REPO))} base:tag", tmp_path, path)
    assert proc.returncode == 1
    assert "runs as uid" in proc.stderr


def test_host_runtime_is_the_venv_with_no_gpu_prefix(tmp_path: Path) -> None:
    proc = _lib(
        'VENV_PY=/v/python; gc_setup host ""; printf "%s|%s\\n" "$PYTEST_PY" "${#GPU_ENV[@]}"',
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "/v/python|0"


def test_gpu_zero_is_refused_before_anything_is_built(tmp_path: Path) -> None:
    path = _stub_docker(tmp_path, "exit 0")
    proc = _lib("GATE_GPU_DEVICE=0 gc_setup container backend-1", tmp_path, path)
    assert proc.returncode == 2
    assert not (tmp_path / "docker.calls").exists()


def _engine_stub(tmp_path: Path, device_ids: str, *, engine: bool = True) -> str:
    """A docker that answers the lookups gc_engine_card makes: project label, engine, its cards."""
    body = f"""case "$*" in
*Labels*) echo otfresh-s2 ;;
"ps -q"*) {"echo engine-1" if engine else "true"} ;;
*DeviceRequests*) echo '{device_ids}' ;;
*) exit 1 ;;
esac"""
    return _stub_docker(tmp_path, body)


def test_the_gate_container_follows_the_card_of_the_stacks_engine(tmp_path: Path) -> None:
    path = _engine_stub(tmp_path, "2")
    proc = _lib("gc_engine_card backend-1", tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "2"
    calls = (tmp_path / "docker.calls").read_text(encoding="utf-8")
    assert "label=com.docker.compose.project=otfresh-s2" in calls
    assert "label=com.docker.compose.service=ot-engine" in calls


@pytest.mark.parametrize(("device_ids", "engine"), [("", True), ("2", False)])
def test_no_engine_card_to_follow_is_reported_as_none(
    tmp_path: Path, device_ids: str, engine: bool
) -> None:
    path = _engine_stub(tmp_path, device_ids, engine=engine)
    proc = _lib("gc_engine_card backend-1", tmp_path, path)
    assert proc.returncode == 1
    assert proc.stdout.strip() == ""


def test_setup_takes_the_engines_card_unless_the_operator_names_one() -> None:
    body = _LIB.read_text(encoding="utf-8")
    m = re.search(r"^gc_setup\(\) \{\n(.*?)^\}\n", body, re.M | re.S)
    assert m
    setup = m.group(1)
    assert 'gpu="${GATE_GPU_DEVICE:-}"' in setup
    assert 'gpu="$(gc_engine_card "$backend")" || gpu=1' in setup
    # The engine's card passes the same never-GPU-0 check as an operator's.
    assert setup.count('gc_valid_gpu "$gpu"') == 2


# --- wiring in run-integration-tests.sh -----------------------------------------------------


def _pytest_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if "-m pytest" in ln and not ln.lstrip().startswith("#")]


def test_every_gate_pytest_phase_goes_through_the_runtime() -> None:
    lines = _pytest_lines(_GATE) + _pytest_lines(_TAIL)
    assert len(lines) >= 9
    for ln in lines:
        assert '"$VENV_PY" -m pytest' not in ln and "$PYTEST_PY" in ln, ln


def test_only_gpu_capable_phases_receive_the_gpu_prefix() -> None:
    with_gpu = [ln for ln in _pytest_lines(_GATE) if '"${GPU_ENV[@]}"' in ln]
    assert len(with_gpu) == 2
    assert any("tests/api/test_selective_reprocess.py" in ln for ln in with_gpu)
    assert any("tests/unit/tooling/test_cuda_device_guard.py" in ln for ln in with_gpu)


def test_container_runtime_is_the_default_and_host_is_opt_in() -> None:
    assert 'PYTEST_RUNTIME="${GATE_PYTEST_RUNTIME:-container}"' in _GATE
    assert "--host-venv) PYTEST_RUNTIME=host ;;" in _GATE
    assert re.search(r'^gc_setup "\$PYTEST_RUNTIME" "\$_backend" \|\|', _GATE, re.M)


# --- backend/Dockerfile.test ----------------------------------------------------------------


def test_dockerfile_default_target_is_the_gate_image() -> None:
    """The `test` target (the GPU test image) left with the Python GPU diarization tests; the
    gate stage is the file's last stage, so a bare `docker build` builds it too."""
    text = (_BACKEND / "Dockerfile.test").read_text(encoding="utf-8")
    froms = re.findall(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", text, re.M)
    assert froms[-1] == ("test-base", "gate")
    assert all(stage != "test" for _, stage in froms)


def test_gate_dev_tools_are_exactly_pinned_in_requirements_dev() -> None:
    """`identify` comes from the gate stage's grep of requirements-dev.txt; pytest-cov and
    import-linter arrive with requirements-test.txt, which every stage of the file installs."""
    for req, name in (
        ("requirements-dev.txt", "identify"),
        ("requirements-test.txt", "pytest-cov"),
        ("requirements-test.txt", "import-linter"),
    ):
        text = (_BACKEND / req).read_text(encoding="utf-8")
        assert len(re.findall(rf"^{re.escape(name)}==\S+", text, re.M)) == 1, (req, name)


def _gate_pin_names() -> tuple[set[str], int]:
    """The names the gate stage greps out of requirements-dev.txt, and the count it insists on."""
    text = (_BACKEND / "Dockerfile.test").read_text(encoding="utf-8")
    names = re.search(r"grep -E '\^\(([^)]+)\)==", text)
    count = re.search(r'test "\$\(wc -l < /tmp/gate-pins\.txt\)" -eq (\d+)', text)
    assert names and count, "the gate stage no longer installs its dev pins by name"
    return set(names.group(1).split("|")), int(count.group(1))


def test_the_gate_stage_installs_the_pins_that_tests_and_guards_import() -> None:
    """D-025: the gate runs the suite in the shipped image, where only the pins named here exist.
    `defusedxml` is imported by the junit readers (scripts/lib/junit_failed.py, the tier-matrix
    and docs-live guards, the bench scorers) and `libcst` by the move tool, so tests of each failed
    with ModuleNotFoundError there while passing in the venv. The count check must follow the list."""
    names, count = _gate_pin_names()
    assert {"defusedxml", "libcst"} <= names
    assert count == len(names)
    dev = (_BACKEND / "requirements-dev.txt").read_text(encoding="utf-8")
    for name in names:
        assert len(re.findall(rf"^{re.escape(name)}==\S+", dev, re.M)) == 1, name


def test_the_base_image_probe_container_claims_no_compose_project(tmp_path: Path) -> None:
    """`gc_check_base` runs the STACK's image, which compose labelled; the probe container must
    blank those labels and carry a fixed name, or it counts as the stack's backend while it runs."""
    listing = tmp_path / "labels.txt"
    listing.write_text(_COMPOSE_LABELS, encoding="utf-8")
    path = _stub_docker(
        tmp_path,
        f'case "$*" in *range*) cat {listing} ;; run*) id -u ;; *) echo sha256:base ;; esac',
    )
    proc = _lib(f"gc_check_base {shlex.quote(str(_REPO))} base:tag", tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    run = next(
        c for c in (tmp_path / "docker.calls").read_text().splitlines() if c.startswith("run ")
    )
    for key in ("project", "service", "version"):
        assert f"--label com.docker.compose.{key}= " in run, run
    assert re.search(r"--name otgate-basecheck-\d+ ", run), run
    assert "org.opencontainers.image.title" not in run


def test_the_base_image_is_not_run_when_its_labels_cannot_be_read(tmp_path: Path) -> None:
    path = _stub_docker(tmp_path, 'case "$*" in *range*) exit 1 ;; *) echo 1000 ;; esac')
    proc = _lib(f"gc_check_base {shlex.quote(str(_REPO))} base:tag", tmp_path, path)
    assert proc.returncode == 1
    calls = (tmp_path / "docker.calls").read_text().splitlines()
    assert not any(c.startswith("run ") for c in calls)
