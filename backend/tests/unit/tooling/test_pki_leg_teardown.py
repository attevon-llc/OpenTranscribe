"""``scripts/ops/pki/run-pki-e2e-leg.sh`` must stop the PKI prod stack on EVERY exit path (#1222).

The stop used to be the script's last statement, so Ctrl-C/SIGTERM between ``opentr.sh start``
and that line left a prod+nginx+PKI stack bound to the stock ports. A real PKI run needs a
~10 minute prod build, so these tests drive the REAL script inside a throwaway copy of the repo
layout it expects, with stub ``opentr.sh`` / ``setup-test-pki.sh`` / python / ``docker`` / ``curl``.
That proves the trap logic; it does NOT prove anything about the real stack (see
``docs/design/v060_test_hygiene_audit.md``).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from pathlib import Path

import pytest
from fixtures.sigint import assert_signal_is_caught
from fixtures.sigint import with_default_sigint

REPO_ROOT = Path(__file__).resolve().parents[4]
LEG = REPO_ROOT / "scripts" / "ops" / "pki" / "run-pki-e2e-leg.sh"
#: The leg runs the isolated `otfresh-pki` deployment (plan 7.6) and removes it on every exit.
STOP = "opentr fresh-destroy pki --yes"


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    dest = root / "scripts" / "ops" / "pki" / LEG.name
    dest.parent.mkdir(parents=True)
    shutil.copy(LEG, dest)
    (root / "scripts" / "lib").mkdir()
    shutil.copy(LEG.parents[2] / "lib" / "log.sh", root / "scripts" / "lib" / "log.sh")
    shutil.copy(LEG.parents[2] / "lib" / "fresh-stack-claim.sh", root / "scripts" / "lib")
    log = root / "calls.log"
    _write(
        root / "opentr.sh",
        f'#!/bin/bash\necho "opentr $*" >> "{log}"\n'
        f'claim="{root}/.release/.fresh-claims/otfresh-pki.run-id"\n'
        f'[[ "$1" == start && -f "$claim" ]] && echo "claimed-at-start $(cat "$claim")" >> "{log}"\n'
        '[[ "$1" == start ]] && echo "start-flower-len ${#FLOWER_PASSWORD}" >> "' + str(log) + '"\n'
        '[[ "$1" == start && -n "${STUB_START_FAIL:-}" ]] && exit 1\nexit 0\n',
    )
    _write(
        root / "scripts" / "ops" / "pki" / "setup-test-pki.sh",
        f'#!/bin/bash\necho setup >> "{log}"\n[[ -n "${{STUB_SETUP_FAIL:-}}" ]] && exit 1\nexit 0\n',
    )
    _write(
        root / "backend" / "venv" / "bin" / "python",
        f'#!/bin/bash\necho pytest >> "{log}"\n'
        'if [[ -n "${STUB_PYTEST_HANG:-}" ]]; then\n'
        # A read-write open of a fifo never blocks; held before announcing, so the test's
        # release cannot arrive before there is a reader. Parked until the signal is sent.
        '  exec 3<>"$STUB_PYTEST_HANG"\n  echo STUB-PYTEST-RUNNING\n  read -r _ <&3\n'
        "else\n  echo STUB-PYTEST-RUNNING\nfi\n"
        '[[ -n "${STUB_PYTEST_FAIL:-}" ]] && exit 1\nexit 0\n',
    )
    # The real library is covered by test_stack_target.py; here it only has to answer, and to be
    # told to refuse, so the leg's own ordering and cleanup can be driven.
    _write(
        root / "scripts" / "lib" / "stack-target.sh",
        f"""st_require_prestart() {{ echo "prestart $*" >> "{log}"; [[ -z "${{STUB_PRESTART_FAIL:-}}" ]] &&
    {{ [[ -z "${{STUB_NO_ENV_FLOWER:-}}" || -n "${{FLOWER_PASSWORD:-}}" || "$*" != *env:FLOWER_PASSWORD* ]]; }}; }}
st_target() {{ echo "target $*" >> "{log}"; ST_PROJECT=stub; }}
st_require() {{ echo "require $*" >> "{log}"; [[ -z "${{STUB_REQUIRE_FAIL:-}}" ]]; }}
""",
    )
    # The port-block registry (scripts/lib/port_blocks.py, tested in test_port_blocks.py) only
    # has to answer: the `pki` block and its mTLS port, and a refusal on demand.
    _write(
        root / "scripts" / "lib" / "port-blocks.sh",
        'port_block_offset() { [[ "$1" == pki ]] && echo 1600; }\n'
        'port_block_probe() { [[ -z "${STUB_BLOCK_BUSY:-}" ]]; }\n',
    )
    _write(
        root / "scripts" / "lib" / "port_blocks.py",
        "import sys\nif sys.argv[1:] == ['ports', 'pki']:\n    print('PKI_HTTPS_PORT=6782')\n",
    )
    stubs = root / "stubs"
    _write(stubs / "docker", "#!/bin/bash\nexit 0\n")
    _write(stubs / "curl", "#!/bin/bash\nexit 0\n")
    return root


def _run(root: Path, *args: str, **env: str) -> subprocess.Popen[str]:
    full = {**os.environ, "PATH": f"{root / 'stubs'}:{os.environ['PATH']}", **env}
    return subprocess.Popen(
        with_default_sigint(
            ["bash", str(root / "scripts" / "ops" / "pki" / LEG.name), "--yes", *args]
        ),
        env=full,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def _calls(root: Path) -> list[str]:
    log = root / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_passing_run_stops_the_stack_once(fake_repo: Path) -> None:
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    assert _calls(fake_repo).count(STOP) == 1, _calls(fake_repo)


def test_failing_pytest_still_stops_the_stack_and_keeps_the_gate_code(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_PYTEST_FAIL="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 1, out
    assert STOP in _calls(fake_repo)


def test_failed_start_stops_the_half_started_stack(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_START_FAIL="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 1, out
    assert STOP in _calls(fake_repo)
    assert "pytest" not in _calls(fake_repo)


@pytest.mark.parametrize(("sig", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_interrupt_during_pytest_stops_the_stack(fake_repo: Path, sig: int, code: int) -> None:
    hold = fake_repo / "hold.fifo"
    os.mkfifo(hold)
    proc = _run(fake_repo, STUB_PYTEST_HANG=str(hold))
    try:
        assert proc.stdout is not None
        seen = []
        for line in proc.stdout:  # blocks until the stub announces itself; no polling
            seen.append(line)
            if "STUB-PYTEST-RUNNING" in line:
                break
        else:
            pytest.fail("stub pytest never started:\n" + "".join(seen))
        assert_signal_is_caught(proc.pid, sig)
        proc.send_signal(sig)
        # bash runs its trap only once the foreground stub returns, so the stub is released
        # AFTER the signal is pending: the interrupt cannot lose a race with a finished stub.
        fd = os.open(hold, os.O_WRONLY | os.O_NONBLOCK)  # ENXIO, not a hang, if nothing waits
        try:
            os.write(fd, b"go\n")
        finally:
            os.close(fd)
        rest, _ = proc.communicate(timeout=60)
        out = "".join(seen) + rest
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=30)
    assert proc.returncode == code, out
    assert _calls(fake_repo).count(STOP) == 1, _calls(fake_repo)


def test_keep_stack_leaves_it_up(fake_repo: Path) -> None:
    proc = _run(fake_repo, "--keep-stack")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    assert STOP not in _calls(fake_repo)


def test_setup_failure_never_touches_the_stack(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_SETUP_FAIL="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 1, out
    assert not any(c.startswith("opentr") for c in _calls(fake_repo))


def test_missing_prerequisites_refuse_before_the_image_build(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_PRESTART_FAIL="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 3, out
    calls = _calls(fake_repo)
    assert "prestart env:FLOWER_PASSWORD asset:nginx-ssl" in calls, calls
    assert not any(c.startswith("opentr start") for c in calls), calls


def test_a_missing_flower_password_gets_a_generated_one_for_the_throwaway_stack(
    fake_repo: Path,
) -> None:
    """Pre-flight R7: with FLOWER_PASSWORD in neither the environment nor .env the leg refused
    (rc 3). Its stack is a throwaway fresh deployment, so it generates its own test value."""
    env = {k: v for k, v in os.environ.items() if k != "FLOWER_PASSWORD"}
    full = {**env, "PATH": f"{fake_repo / 'stubs'}:{env['PATH']}", "STUB_NO_ENV_FLOWER": "1"}
    proc = subprocess.Popen(
        ["bash", str(fake_repo / "scripts" / "ops" / "pki" / LEG.name), "--yes"],
        env=full,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    calls = _calls(fake_repo)
    assert "start-flower-len 32" in calls, calls
    assert "prestart env:FLOWER_PASSWORD asset:nginx-ssl" in calls, calls


def test_an_exported_flower_password_is_used_as_it_is(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_NO_ENV_FLOWER="1", FLOWER_PASSWORD="operator-set")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    assert "start-flower-len 12" in _calls(fake_repo)


def test_an_unhealthy_or_stale_stack_is_a_precondition_failure_and_is_stopped(
    fake_repo: Path,
) -> None:
    proc = _run(fake_repo, STUB_REQUIRE_FAIL="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 3, out
    calls = _calls(fake_repo)
    assert "require code=image healthy" in calls and STOP in calls, calls
    assert "pytest" not in calls, calls


def test_with_a_tag_the_leg_runs_the_built_legs_and_builds_nothing(fake_repo: Path) -> None:
    """Owner rule: build once. `release.sh build <tag>` made the legs; 3-pki must run them."""
    proc = _run(fake_repo, "--local-images", "v9.9.9")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    starts = [c for c in _calls(fake_repo) if c.startswith("opentr start")]
    assert starts == [
        "opentr start prod --fresh pki --port-offset 1600 --with-pki --local-images v9.9.9"
    ], starts


def test_the_tag_can_come_from_the_environment(fake_repo: Path) -> None:
    proc = _run(fake_repo, OT_LOCAL_IMAGES_TAG="v9.9.9")
    proc.communicate(timeout=60)
    assert (
        "opentr start prod --fresh pki --port-offset 1600 --with-pki --local-images v9.9.9"
        in _calls(fake_repo)
    )


def test_without_a_tag_a_standalone_run_still_builds(fake_repo: Path) -> None:
    proc = _run(fake_repo)
    proc.communicate(timeout=60)
    assert "opentr start prod --fresh pki --port-offset 1600 --with-pki --build" in _calls(
        fake_repo
    )


def test_an_mtls_listener_that_does_not_answer_fails_without_polling(fake_repo: Path) -> None:
    """`up --wait` already waited for the frontend nginx's healthcheck: one probe, no loop."""
    (fake_repo / "stubs" / "curl").write_text("#!/bin/bash\nexit 7\n")
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 1, out
    assert "does not answer" in out
    assert _calls(fake_repo).count(STOP) == 1


def test_a_busy_pki_block_is_a_precondition_and_starts_nothing(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_BLOCK_BUSY="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 3, out
    assert not any(c.startswith("opentr start") for c in _calls(fake_repo)), _calls(fake_repo)


def test_the_mtls_suite_targets_the_blocks_port(fake_repo: Path) -> None:
    text = LEG.read_text()
    assert 'PKI_E2E_URL="https://localhost:${PKI_PORT}"' in text
    assert "./opentr.sh stop" not in text, "the leg never stops the stock stack any more"


def test_the_stack_is_claimed_for_the_pipeline_run_and_released_after(fake_repo: Path) -> None:
    """Pre-review 2026-12-21 F14: an unclaimed otfresh-pki made the same run's `test` stage and
    stock scenarios read it as a rival. It is claimed before `start`, and the claim goes with it."""
    proc = _run(fake_repo, OT_PIPELINE_RUN_ID="run-42")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0, out
    assert "claimed-at-start run-42" in _calls(fake_repo), _calls(fake_repo)
    assert not (fake_repo / ".release" / ".fresh-claims" / "otfresh-pki.run-id").exists()
