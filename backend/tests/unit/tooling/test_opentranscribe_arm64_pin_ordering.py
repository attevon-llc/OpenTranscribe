"""Issue #896's remaining gap: `arm64_deployment_preflight` reached the lite image pin
only on `start`, not on `restart`/`update`/`update-full`/`status`/`clean`/`shell`/
`health`/`logs`/`compose-files`/`stop`.

`get_compose_files()` calls `arm64_deployment_preflight` internally, but ALWAYS from
inside a `compose_files=$(get_compose_files)` command substitution — a subshell. Its
`export DEPLOYMENT_MODE=lite` dies with that subshell the instant it exits, before the
`docker compose` invocation that needs it (which interpolates ${DEPLOYMENT_MODE} and
${BACKEND_LITE_IMAGE} itself) ever sees it. Only the `start)` arm additionally called
`arm64_deployment_preflight` as a plain statement, so it alone worked.

The fix is a single `apply_deployment_pins()` wrapper (arm64 preflight, then the
frontend bind host) called once by every arm. This file pins that the
preflight's export reaches `docker compose` on every arm and that the wrapper runs it first.

Runs the REAL shipped `opentranscribe.sh` through `subprocess`, with `docker`/`nvidia-smi`/
`uname` stubbed on `PATH` — same convention as `test_compose_file_selection.py`. The `docker`
stub logs the `DEPLOYMENT_MODE` env var it saw on every `docker compose ...` invocation, so a
test can observe what the real command would have received in its own environment, without a
live daemon.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
MANAGER = REPO_ROOT / "opentranscribe.sh"
COMMON = REPO_ROOT / "scripts" / "lib" / "common.sh"

pytestmark = pytest.mark.skipif(
    not MANAGER.exists() or not COMMON.exists(),
    reason="opentranscribe.sh or scripts/lib/common.sh not present in this checkout",
)


def _extract_function(script: Path, name: str) -> str:
    fn = subprocess.run(
        ["sed", "-n", f"/^{re.escape(name)}() {{/,/^}}/p", str(script)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert fn.strip(), f"{name}() not found in {script}"
    return fn


# --------------------------------------------------------------------------- #
# Harness: a fake curl-style install directory, driven through the REAL script
# --------------------------------------------------------------------------- #


def _make_arm64_install(
    tmp_path: Path,
    *,
    machine: str = "aarch64",
    env_lines: tuple[str, ...] = (),
) -> tuple[Path, Path]:
    """A fake install directory plus a stubbed `docker`/`nvidia-smi`/`uname` on PATH,
    so `./opentranscribe.sh <cmd>` runs as a real subprocess with no Docker daemon, no
    network, and a deterministic host architecture.

    Returns (install_dir, docker_invocations_log_file). The log records every
    `docker ...` invocation's DEPLOYMENT_MODE and full argv, one line per call — so a
    test can see exactly what environment the real `docker compose` command would have
    run in, without needing a working daemon.
    """
    install = tmp_path / "install"
    install.mkdir(parents=True)
    (install / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (install / "deploy/compose/docker-compose.prod.yml").parent.mkdir(parents=True, exist_ok=True)
    (install / "deploy/compose/docker-compose.prod.yml").write_text(
        "services: {}\n", encoding="utf-8"
    )

    scripts_dir = install / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "common.sh").write_bytes(COMMON.read_bytes())

    (install / "opentranscribe.sh").write_bytes(MANAGER.read_bytes())
    (install / "opentranscribe.sh").chmod(0o755)

    default_env = [
        "DEPLOYMENT_MODE=full",
        "OT_IMAGE_TAG=v0.5.0",
        "HUGGINGFACE_TOKEN=hf_dummy",
        # A real install has a KMS key; `start` refuses a key-less .env while encryption is
        # on (pinned in test_opentr_minio_kms_first_run.py). Test value only.
        "MINIO_KMS_SECRET_KEY=opentranscribe-key:" + "A" * 43 + "=",
    ]
    (install / ".env").write_text("\n".join(default_env + list(env_lines)) + "\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_log = tmp_path / "docker-invocations.log"
    docker_log.write_text("", encoding="utf-8")

    docker_script = (
        "#!/bin/bash\n"
        'if [ "$1" = "info" ]; then echo " Runtimes: runc"; exit 0; fi\n'
        # A real host's Compose is above the manager's 2.24.0 floor (contract C17); answered
        # before logging so the log keeps only the calls this file asserts on.
        'if [ "$*" = "compose version --short" ]; then echo 2.29.1; exit 0; fi\n'
        f'echo "DEPLOYMENT_MODE=${{DEPLOYMENT_MODE:-<unset>}} ARGV=$*" >> "{docker_log}"\n'
        "exit 0\n"
    )
    docker_bin = bin_dir / "docker"
    docker_bin.write_text(docker_script, encoding="utf-8")
    docker_bin.chmod(0o755)

    # No card at all. Not reached on these hosts (nvidia runtime is reported absent above),
    # but stubbed for safety.
    nvidia_smi = bin_dir / "nvidia-smi"
    nvidia_smi.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    nvidia_smi.chmod(0o755)

    uname_bin = bin_dir / "uname"
    uname_bin.write_text(
        "#!/bin/bash\n"
        f'if [ "$1" = "-m" ]; then echo "{machine}"; exit 0; fi\n'
        'exec /usr/bin/uname "$@"\n',
        encoding="utf-8",
    )
    uname_bin.chmod(0o755)

    return install, docker_log


def _run_cmd(
    tmp_path: Path,
    args: list[str],
    *,
    machine: str = "aarch64",
    env_lines: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess, str]:
    install, docker_log = _make_arm64_install(tmp_path, machine=machine, env_lines=env_lines)
    bin_dir = docker_log.parent / "bin"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    proc = subprocess.run(
        ["./opentranscribe.sh", *args],
        cwd=str(install),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    docker_calls = docker_log.read_text(encoding="utf-8")
    return proc, docker_calls


def _deployment_mode_for_compose_calls(docker_calls: str) -> str:
    """The DEPLOYMENT_MODE seen by the first `docker compose ...` invocation.

    Deliberately skips any `docker run ...` invocation (e.g. fix_model_cache_permissions'
    permission-fix container, which some arms run BEFORE apply_deployment_pins) — only a
    `docker compose` call is what the real script's overlay/pin selection is about.
    """
    for line in docker_calls.splitlines():
        if line.startswith("DEPLOYMENT_MODE=") and " ARGV=compose " in line:
            rest = line[len("DEPLOYMENT_MODE=") :]
            return rest.split(" ARGV=", 1)[0]
    raise AssertionError(
        f"no `docker compose ...` invocation was logged; full log:\n{docker_calls!r}"
    )


# --------------------------------------------------------------------------- #
# Dynamic behaviour: real script, real subprocess, fake docker/uname/nvidia-smi
# --------------------------------------------------------------------------- #


def test_restart_on_arm64_hands_docker_compose_the_lite_deployment_mode(tmp_path: Path):
    proc, docker_calls = _run_cmd(tmp_path, ["restart"], machine="aarch64")
    assert proc.returncode == 0, f"restart exited {proc.returncode}\nstderr:\n{proc.stderr}"
    mode = _deployment_mode_for_compose_calls(docker_calls)
    assert mode == "lite", (
        f"expected `restart` on an arm64 host to export DEPLOYMENT_MODE=lite to docker compose, "
        f"got {mode!r} (DEPLOYMENT_MODE=full is on disk here, so a missing plain-statement "
        f"preflight leaves it unset).\nstderr:\n{proc.stderr}"
    )


def test_status_on_arm64_hands_docker_compose_the_lite_deployment_mode(tmp_path: Path):
    proc, docker_calls = _run_cmd(tmp_path, ["status"], machine="aarch64")
    assert proc.returncode == 0, f"status exited {proc.returncode}\nstderr:\n{proc.stderr}"
    mode = _deployment_mode_for_compose_calls(docker_calls)
    assert mode == "lite", f"`status` on arm64 must export DEPLOYMENT_MODE=lite, got {mode!r}"


def test_start_on_arm64_still_hands_docker_compose_the_lite_deployment_mode_control(
    tmp_path: Path,
):
    """Positive control: `start` always called arm64_deployment_preflight explicitly, so it
    stays green with or without the wrapper — it is the one arm the bug never affected.
    """
    proc, docker_calls = _run_cmd(tmp_path, ["start"], machine="aarch64")
    assert proc.returncode == 0, f"start exited {proc.returncode}\nstderr:\n{proc.stderr}"
    mode = _deployment_mode_for_compose_calls(docker_calls)
    assert mode == "lite", f"`start` on arm64 must export DEPLOYMENT_MODE=lite: got {mode!r}"


def test_amd64_full_deployment_never_gets_the_lite_export_control(tmp_path: Path):
    """Must-stay-clean: an amd64 host with DEPLOYMENT_MODE=full must never get the lite
    pin, on any arm — before or after this fix.
    """
    proc, docker_calls = _run_cmd(tmp_path, ["restart"], machine="x86_64")
    assert proc.returncode == 0, f"restart exited {proc.returncode}\nstderr:\n{proc.stderr}"
    mode = _deployment_mode_for_compose_calls(docker_calls)
    assert mode == "<unset>", (
        f"an amd64 full deployment must not export DEPLOYMENT_MODE from this path, got {mode!r}"
    )


# --------------------------------------------------------------------------- #
# Structural: every get_compose_files() consumer applies the pins first
# --------------------------------------------------------------------------- #


def _command_bodies(source: str) -> dict[str, str]:
    """Return {name: body} for every command implementation in the script.

    The `case "${1:-help}" in` dispatcher only forwards to `cmd_<name>` functions (it must
    keep forwarding — checked below, so this cannot silently scan nothing); each command's
    own body is what resolves the compose chain. `update_check_rollback_compat` is the one
    helper that resolves a chain of its own, before the stack is torn down.
    """
    marker = '\ncase "${1:-help}" in\n'
    assert marker in source, (
        "the top-level case dispatch block was not found — this structural guard would "
        "scan nothing and every assertion below would be vacuous"
    )
    dispatch = source[source.index(marker) :]
    forwarded = set(re.findall(r"^\s+(cmd_\w+) \"\$@\"$", dispatch, re.MULTILINE))
    assert len(forwarded) >= 12, f"the dispatcher forwards to only {sorted(forwarded)}"

    bodies: dict[str, str] = {}
    for name in sorted(forwarded) + ["update_check_rollback_compat"]:
        fn_marker = f"\n{name}() {{\n"
        assert fn_marker in source, f"{name}() is not defined at top level"
        start = source.index(fn_marker) + len(fn_marker)
        bodies[name] = source[start : source.index("\n}\n", start)]
    return bodies


_EXEMPT_ARMS = {"cmd_backup_restore"}


def _strip_comment_lines(text: str) -> str:
    """Drop full-line comments before searching for call sites.

    Several arms mention `get_compose_files` (and, now, `apply_deployment_pins`) BY NAME
    in prose above the real call — e.g. `compose-files)`'s own header explains what
    `get_compose_files()` is for before the arm ever calls it. A raw substring search
    over the untouched arm body finds that prose mention first and reports a false
    "get_compose_files precedes apply_deployment_pins" offender. Real code in this file
    is never indented to start with `#`, so this is a safe, simple filter.
    """
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))


def test_every_compose_chain_consumer_applies_the_deployment_pins_first():
    source = MANAGER.read_text(encoding="utf-8")
    arms = {label: _strip_comment_lines(body) for label, body in _command_bodies(source).items()}

    consumers = [label for label, body in arms.items() if "get_compose_files" in body]
    assert len(consumers) >= 12, (
        f"expected at least 12 commands to consume get_compose_files(), found only "
        f"{len(consumers)}: {consumers} — either the splitter is not matching correctly "
        "(making this whole test vacuous) or a consumer arm was removed"
    )

    offenders = []
    for label in consumers:
        if label in _EXEMPT_ARMS:
            continue
        body = arms[label]
        gcf_idx = body.index("get_compose_files")
        pins_idx = body.find("apply_deployment_pins")
        if pins_idx == -1 or pins_idx > gcf_idx:
            offenders.append(label)
    assert not offenders, (
        f"these commands resolve get_compose_files() without an earlier "
        f"apply_deployment_pins call in the same command: {offenders}"
    )

    # The exemption set must be EXACTLY {"backup|restore"} — a second silent exemption
    # (an arm that resolves compose_files with no apply_deployment_pins call ANYWHERE in
    # its body, not merely out of order) must fail loudly here rather than pass by
    # coincidence.
    fully_exempt = [label for label in consumers if "apply_deployment_pins" not in arms[label]]
    assert fully_exempt == sorted(_EXEMPT_ARMS), (
        f"expected exactly the documented exemption {_EXEMPT_ARMS}, found: {fully_exempt}"
    )


def test_apply_deployment_pins_runs_the_arm64_preflight_first():
    fn = _extract_function(MANAGER, "apply_deployment_pins")
    order = [
        "arm64_deployment_preflight",
        "pin_frontend_bind_host",
    ]
    indices = [fn.index(call) for call in order]
    assert indices == sorted(indices), (
        f"apply_deployment_pins must call {order} in that exact order — arm64 preflight "
        "first, since it is the only one that can change DEPLOYMENT_MODE and every "
        f"later decision reads it. Found body:\n{fn}"
    )


def test_the_preflight_export_control_dies_in_a_command_substitution():
    """Must-fire mechanism control: proves the underlying hazard this whole fix is about
    — an export made inside `$(...)` never reaches the calling shell.
    """
    out = subprocess.run(
        ["bash", "-c", 'out=$(export FOO=bar); echo "${FOO:-UNSET}"'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out == "UNSET", "fixture is wrong: this must demonstrate the export not propagating"
