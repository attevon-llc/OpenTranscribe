"""``scripts/ops/pki/run-pki-e2e-leg.sh``: its own config, and the stack stopped on EVERY exit path.

Teardown (#1222): the stop used to be the script's last statement, so Ctrl-C/SIGTERM between
``opentr.sh start`` and that line left a prod+nginx+PKI stack bound to the stock ports.

Config (D-073): the leg started its production-mode stack from this checkout, on the operator's dev
``.env``, and the backend refused to boot on its weak ``FLOWER_PASSWORD``. It now starts from a tree
``isolated-prod-env.sh prepare pki`` generates. The fake prepare here writes that tree's ``.env``
with the REAL generator (``et_write_prod_env`` over the real ``.env.example``), the stub
``opentr.sh`` sources ``./.env`` the way the real one does, and what it saw is run through the
backend's REAL hardened-boot check.

A real PKI run needs a prod stack, so these tests drive the REAL script inside a throwaway copy of
the repo layout it expects, with stub ``opentr.sh`` / prepare / python / ``docker`` / ``curl``.
That proves the leg's logic; it does NOT prove anything about the real stack.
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

from tests.unit.tooling._pipeline_pkg import load

early = load("early")

REPO_ROOT = Path(__file__).resolve().parents[4]
LEG = REPO_ROOT / "scripts" / "ops" / "pki" / "run-pki-e2e-leg.sh"
#: The leg runs the isolated `otfresh-pki` deployment (plan 7.6) and removes it on every exit.
STOP = "opentr fresh-destroy pki --yes"
#: The pipeline's grant in every run unless a test says otherwise.
GRANT = "2"
#: The operator's dev .env: every value the hardened boot refuses (startup_validation.py).
OPERATOR_ENV = (
    "FLOWER_PASSWORD=flower\nJWT_SECRET_KEY=changeme\n"
    "ENCRYPTION_KEY=this_should_be_changed_in_production\nREDIS_PASSWORD=\n"
    "MINIO_KMS_AUTO_ENCRYPTION=off\nGPU_DEVICE_ID=1\n"
)


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in (
        "scripts/ops/pki/run-pki-e2e-leg.sh",
        "scripts/ops/pki/pki-trust-settle.sh",
        "scripts/lib/log.sh",
        "scripts/lib/fresh-stack-claim.sh",
        "scripts/lib/env_reader.py",
        "scripts/release-tests/lib/env-template.sh",
        ".env.example",
    ):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, dest)
    (root / ".env").write_text(OPERATOR_ENV)
    log = root / "calls.log"
    # Sources ./.env as opentr_load_env does, then records what a start would hand compose.
    _write(
        root / "opentr.sh",
        f'#!/bin/bash\necho "opentr $*" >> "{log}"\n'
        f'claim="{root}/.release/.fresh-claims/otfresh-pki.run-id"\n'
        f'[[ "$1" == start && -f "$claim" ]] && echo "claimed-at-start $(cat "$claim")" >> "{log}"\n'
        'if [[ "$1" == start ]]; then\n'
        f'  echo "start-cwd $PWD" >> "{log}"\n'
        "  set -a; source ./.env; set +a\n"
        "  while IFS= read -r line; do key=${line%%=*}\n"
        '    [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] && printf "%s=%s\\n" "$key" "${!key}"\n'
        f'  done < ./.env > "{root}/start-env.txt"\n'
        "fi\n"
        '[[ "$1" == start && -n "${STUB_START_FAIL:-}" ]] && exit 1\nexit 0\n',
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
        f"""st_require_prestart() {{ echo "prestart $*" >> "{log}"; [[ -z "${{STUB_PRESTART_FAIL:-}}" ]]; }}
st_target() {{ echo "target $*" >> "{log}"; ST_PROJECT=stub; }}
st_require() {{ echo "require $*" >> "{log}"; [[ -z "${{STUB_REQUIRE_FAIL:-}}" ]]; }}
""",
    )
    # --print-trusted-proxies: what the project network gives (the fragment below holds the same).
    _write(
        root / "scripts" / "ops" / "pki" / "generate-test-env.sh",
        'echo "${STUB_DERIVED:-127.0.0.1/32,10.200.2.0/24}"\n',
    )
    # Stand-in for isolated-prod-env.sh prepare: the tree gets the stubs and a .env from the REAL
    # generator; the operator's .env is never copied.
    _write(
        root / "prepare.sh",
        f'#!/bin/bash\necho "prepare $*" >> "{log}"\n'
        '[[ -n "${STUB_PREPARE_FAIL:-}" ]] && exit "$STUB_PREPARE_FAIL"\n'
        'dir="${@: -1}"\n'
        'mkdir -p "$dir/scripts/lib" "$dir/scripts/ops/pki/test-certs"\n'
        f'cp "{root}/opentr.sh" "$dir/"\n'
        f'cp "{root}/scripts/lib/stack-target.sh" "$dir/scripts/lib/"\n'
        f'cp "{root}/scripts/ops/pki/generate-test-env.sh" "$dir/scripts/ops/pki/"\n'
        f'source "{root}/scripts/release-tests/lib/env-template.sh"\n'
        f'et_write_prod_env "{root}/.env.example" "$dir/.env"\n'
        "echo \"PKI_TRUSTED_PROXIES='127.0.0.1/32,10.200.2.0/24'\""
        ' > "$dir/scripts/ops/pki/test-certs/pki-test.env"\n'
        'echo "$dir"\n',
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
    _write(
        stubs / "docker",
        '#!/bin/bash\n[[ "$1 $2" == "volume ls" && -n "${STUB_OLD_VOLUMES:-}" ]]'
        " && echo otfresh-pki_postgres_data\nexit 0\n",
    )
    _write(stubs / "curl", "#!/bin/bash\nexit 0\n")
    return root


def _env(root: Path, **env: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in ("GPU_DEVICE_ID", "FLOWER_PASSWORD")}
    return {
        **base,
        "PATH": f"{root / 'stubs'}:{os.environ['PATH']}",
        "OT_PKI_PREPARE": str(root / "prepare.sh"),
        "GPU_DEVICE_ID": GRANT,
        **env,
    }


def _run(root: Path, *args: str, **env: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        with_default_sigint(
            ["bash", str(root / "scripts" / "ops" / "pki" / LEG.name), "--yes", *args]
        ),
        env=_env(root, **env),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def _calls(root: Path) -> list[str]:
    log = root / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _trees(root: Path) -> list[Path]:
    return sorted((root / ".claude" / "tmp").glob("pki-leg.*"))


def _start_env(root: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (root / "start-env.txt").read_text().splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def test_the_stack_boots_hardened_on_generated_secrets_not_the_operators(
    fake_repo: Path, tmp_path: Path
) -> None:
    """D-073. Must fail on the old leg: it started from this checkout, so the start sourced the
    operator's .env and the real hardened-boot check refuses its weak FLOWER_PASSWORD."""
    proc = _run(fake_repo, "--local-images", "v9.9.9")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    calls = _calls(fake_repo)
    assert f"start-cwd {fake_repo}" not in calls, "started on the operator's .env"
    seen = _start_env(fake_repo)
    assert seen["FLOWER_PASSWORD"] != "flower"
    assert seen["ENVIRONMENT"] == "production"
    res = early.boot_check(seen, tmp_path)
    assert res.returncode == 0, res.stderr[-800:]


def test_the_tree_is_prepared_for_the_pki_deployment_and_removed_with_the_stack(
    fake_repo: Path,
) -> None:
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    calls = _calls(fake_repo)
    prepare = next(c for c in calls if c.startswith("prepare "))
    want = f"prepare prepare pki --name pki --dir {fake_repo}/.claude/tmp/pki-leg."
    assert prepare.startswith(want), prepare
    tree = prepare.split("--dir ", 1)[1]
    assert f"start-cwd {tree}" in calls, calls
    assert _trees(fake_repo) == [], "the tree (and its generated secrets) outlived the stack"


def test_a_tree_that_cannot_be_prepared_starts_nothing(fake_repo: Path) -> None:
    """Without a tree the only config left is the operator's: the leg must not fall back to it."""
    proc = _run(fake_repo, STUB_PREPARE_FAIL="3")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 3, out
    assert not any(c.startswith("opentr") for c in _calls(fake_repo)), _calls(fake_repo)
    assert _trees(fake_repo) == []


def test_leftover_volumes_refuse_before_any_tree_or_start(fake_repo: Path) -> None:
    """New secrets every run: Postgres would reject them against an old volume minutes in."""
    proc = _run(fake_repo, STUB_OLD_VOLUMES="1")
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 3, out
    assert "otfresh-pki_postgres_data" in out
    assert not any(c.startswith(("prepare", "opentr")) for c in _calls(fake_repo))


def test_the_engine_runs_on_the_granted_card(fake_repo: Path) -> None:
    """The old leg's .env won over the pipeline's grant (it ran on GPU 1 when granted GPU 2)."""
    proc = _run(fake_repo, "--local-images", "v9.9.9")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    starts = [c for c in _calls(fake_repo) if c.startswith("opentr start")]
    assert starts == [
        "opentr start prod --fresh pki --port-offset 1600 --with-pki --gpu-device 2"
        " --local-images v9.9.9"
    ], starts
    assert _start_env(fake_repo)["GPU_DEVICE_ID"] == GRANT


def test_without_a_grant_the_card_is_the_one_the_operators_env_names(fake_repo: Path) -> None:
    env = _env(fake_repo)
    del env["GPU_DEVICE_ID"]
    proc = subprocess.run(
        ["bash", str(fake_repo / "scripts" / "ops" / "pki" / LEG.name), "--yes"],
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert any("--gpu-device 1 " in c for c in _calls(fake_repo)), _calls(fake_repo)


def test_no_card_anywhere_is_a_precondition(fake_repo: Path) -> None:
    (fake_repo / ".env").write_text("FLOWER_PASSWORD=flower\n")
    env = _env(fake_repo)
    del env["GPU_DEVICE_ID"]
    proc = subprocess.run(
        ["bash", str(fake_repo / "scripts" / "ops" / "pki" / LEG.name), "--yes"],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert not any(c.startswith(("prepare", "opentr")) for c in _calls(fake_repo))


def test_a_fallback_trust_range_gets_one_more_start(fake_repo: Path) -> None:
    """A fresh project's first start trusts the fallback; the project network named another."""
    proc = _run(fake_repo, STUB_DERIVED="127.0.0.1/32,192.168.48.0/20")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    assert len([c for c in _calls(fake_repo) if c.startswith("opentr start")]) == 2


def test_a_settled_trust_range_starts_once(fake_repo: Path) -> None:
    """The fragment single-quotes its values: a quoted match is still a match."""
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    assert len([c for c in _calls(fake_repo) if c.startswith("opentr start")]) == 1


def test_passing_run_stops_the_stack_once(fake_repo: Path) -> None:
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    assert _calls(fake_repo).count(STOP) == 1, _calls(fake_repo)


def test_failing_pytest_still_stops_the_stack_and_keeps_the_gate_code(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_PYTEST_FAIL="1")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 1, out
    assert STOP in _calls(fake_repo)
    assert _trees(fake_repo) == []


def test_failed_start_stops_the_half_started_stack(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_START_FAIL="1")
    out, _ = proc.communicate(timeout=120)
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
    assert _trees(fake_repo) == []


def test_keep_stack_leaves_it_and_its_tree_up(fake_repo: Path) -> None:
    proc = _run(fake_repo, "--keep-stack")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    assert STOP not in _calls(fake_repo)
    trees = _trees(fake_repo)
    assert len(trees) == 1 and str(trees[0]) in out, out


def test_missing_prerequisites_refuse_before_the_image_build(fake_repo: Path) -> None:
    proc = _run(fake_repo, STUB_PRESTART_FAIL="1")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 3, out
    calls = _calls(fake_repo)
    assert "prestart env:FLOWER_PASSWORD asset:nginx-ssl" in calls, calls
    assert not any(c.startswith("opentr start") for c in calls), calls
    assert _trees(fake_repo) == []


def test_an_unhealthy_or_stale_stack_is_a_precondition_failure_and_is_stopped(
    fake_repo: Path,
) -> None:
    proc = _run(fake_repo, STUB_REQUIRE_FAIL="1")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 3, out
    calls = _calls(fake_repo)
    assert "require code=image healthy" in calls and STOP in calls, calls
    assert "pytest" not in calls, calls


def test_the_tag_can_come_from_the_environment(fake_repo: Path) -> None:
    proc = _run(fake_repo, OT_LOCAL_IMAGES_TAG="v9.9.9")
    proc.communicate(timeout=120)
    assert (
        "opentr start prod --fresh pki --port-offset 1600 --with-pki --gpu-device 2"
        " --local-images v9.9.9" in _calls(fake_repo)
    )


def test_without_a_tag_a_standalone_run_still_builds(fake_repo: Path) -> None:
    proc = _run(fake_repo)
    proc.communicate(timeout=120)
    assert (
        "opentr start prod --fresh pki --port-offset 1600 --with-pki --gpu-device 2 --build"
        in _calls(fake_repo)
    )


def test_an_mtls_listener_that_does_not_answer_fails_without_polling(fake_repo: Path) -> None:
    """`up --wait` already waited for the frontend nginx's healthcheck: one probe, no loop."""
    (fake_repo / "stubs" / "curl").write_text("#!/bin/bash\nexit 7\n")
    proc = _run(fake_repo)
    out, _ = proc.communicate(timeout=120)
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
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0, out
    assert "claimed-at-start run-42" in _calls(fake_repo), _calls(fake_repo)
    assert not (fake_repo / ".release" / ".fresh-claims" / "otfresh-pki.run-id").exists()
