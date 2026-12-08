"""The smoke stage's capability probes must read the CONTAINER's answer, not docker's chatter.

HISTORY. `85-smoke.sh` once probed `torch.version.cuda` with `docker run --pull always ... 2>&1`;
docker's "Status: Downloaded newer image" landed in the same capture as the container's stdout
and was read as the probe's value (v0.5.0 smoke run), so a CUDA-less "full" image passed. The
fix pulls separately, captures stdout only and prefixes the answer with a sentinel so "the value
is empty" and "the probe printed nothing" stop being the same string (#681).

NOW. torch is gone from every backend requirements file, so `import torch` fails in a correct
image and the old probe could never pass. The probe asks whether torch is ABSENT
(`importlib.util.find_spec`, which imports nothing) and keeps the sentinel and the
could-not-check rule. The engine's own checks (`ot-engine --version`, the roles on `/healthz`)
are driven here too.

This test drives the REAL functions, extracted from the real script, against a fake `docker` on
PATH, so a rewritten copy cannot pass while the script is wrong.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
SMOKE = REPO_ROOT / "scripts" / "release" / "85-smoke.sh"

#: A fake `docker` faithful to the real one in the respects these probes turn on: pull progress
#: goes to STDERR, the container's answer goes to STDOUT.
FAKE_DOCKER = """#!/usr/bin/env python3
import os, sys

argv = sys.argv[1:]
if argv and argv[0] == "--context":
    argv = argv[2:]
sub = argv[0] if argv else ""
mode = os.environ["FAKE_DOCKER_MODE"]
joined = " ".join(argv)

if sub == "pull":
    if mode == "pullfail":
        sys.stderr.write("Error response from daemon: manifest unknown\\n")
        sys.exit(1)
    print("sha256:deadbeefcafe")
    sys.exit(0)

if sub == "ps":
    if mode != "nobackend":
        print("abc123")
    sys.exit(0)

if sub == "exec":
    if mode == "norole":
        print('ENGINE:{"engine": "ot-engine", "roles": []}')
    elif mode == "notengine":
        print('ENGINE:{"engine": null, "roles": []}')
    else:
        print('ENGINE:{"engine": "ot-engine", "roles": ["jobs.asr", "text.embed"]}')
    sys.exit(0)

if sub == "run":
    # docker announces the pull on stderr whenever --pull is requested.
    if "--pull" in argv:
        sys.stderr.write("Status: Downloaded newer image for davidamacey/x:v0.5.0\\n")

    if "--entrypoint ot-engine" in joined:
        if mode == "engine-wrongarch":
            sys.stderr.write("exec format error\\n")
            sys.exit(126)
        print("ot-engine 0.10.0")
        sys.exit(0)

    if "find_spec" in joined:
        if mode == "runfail":
            sys.stderr.write("exec format error\\n")
            sys.exit(126)
        if mode == "silent":
            sys.exit(0)      # exits 0, prints NOTHING: "could not check"
        print("TORCH:present" if mode == "torch" else "TORCH:absent")
        sys.exit(0)

sys.exit(0)
"""


def extract_function(name: str) -> str:
    """Pull one shell function verbatim out of the real script.

    Extracted rather than reimplemented for the reason `test_opentr_stop_container_scoping.py`
    gives: a reimplementation tests the copy, and would have passed throughout the bug.
    """
    lines = SMOKE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start : end + 1])


def run_harness(tmp_path: Path, mode: str, calls: str, functions: tuple[str, ...]) -> str:
    """Run the real `functions` against the fake docker; return stdout + stderr."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="utf-8")
    fake.chmod(0o755)
    # `sleep` would make the bounded engine wait cost a minute; the loop's bound is what is tested.
    nosleep = bindir / "sleep"
    nosleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    nosleep.chmod(0o755)

    harness = tmp_path / "harness.sh"
    harness.write_text(
        "set -uo pipefail\n"
        "RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''\n"
        "fail=0\n"
        "probe_ran=0;    probe_unrunnable=()\n"
        "cap_checked=0;  cap_mismatch=()\n"
        "engine_checked=0; engine_wrong=()\n"
        'record() { echo "RECORD $1 $2 ${3:-}"; }\n'
        + "".join(f"{extract_function(fn)}\n" for fn in functions)
        + f"{calls}\n"
        # The verdict, as orthogonal facts, matching the stage's own criteria split.
        + 'echo "VERDICT fail=${fail} ran=${probe_ran} unrunnable=${#probe_unrunnable[@]} '
        'mismatch=${#cap_mismatch[@]} engine_wrong=${#engine_wrong[@]}"\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env["FAKE_DOCKER_MODE"] = mode
    proc = subprocess.run(
        ["bash", str(harness)], capture_output=True, text=True, env=env, timeout=60, check=False
    )
    return proc.stdout + proc.stderr


def verdict(output: str) -> dict[str, int]:
    line = next(ln for ln in output.splitlines() if ln.startswith("VERDICT "))
    return {k: int(v) for k, v in (kv.split("=") for kv in line.split()[1:])}


def probe(tmp_path: Path, mode: str) -> dict[str, int]:
    out = run_harness(
        tmp_path,
        mode,
        'assert_no_torch "probe" "davidamacey/x:v0.5.0" "" || true',
        ("assert_no_torch",),
    )
    return verdict(out)


@pytest.fixture(autouse=True)
def _needs_bash():
    if shutil.which("bash") is None:  # bash is present everywhere here
        pytest.skip("bash not available")


def test_the_script_and_functions_still_exist():
    """GUARD THE GUARD: a rename would make every case below silently vacuous."""
    assert SMOKE.is_file(), f"missing {SMOKE}"
    for name in ("assert_no_torch", "assert_engine_binary_runs", "assert_engine_roles"):
        assert len(extract_function(name).splitlines()) > 10, f"{name}: implausible body"


class TestTorchAbsence:
    def test_a_torch_free_image_passes(self, tmp_path: Path):
        v = probe(tmp_path, "absent")
        assert v["fail"] == 0 and v["mismatch"] == 0 and v["ran"] == 1

    def test_an_image_that_ships_torch_fails_as_a_mismatch(self, tmp_path: Path):
        """The requirements regression this probe exists to catch."""
        v = probe(tmp_path, "torch")
        assert v["fail"] == 1
        assert v["mismatch"] == 1
        assert v["unrunnable"] == 0, "the probe ran fine; this is a real disagreement"

    def test_the_old_torch_cuda_probe_would_have_failed_a_correct_image(self):
        """Pin the reason for the change: `import torch` is an error in a torch-free image."""
        body = extract_function("assert_no_torch")
        assert "import torch" not in body
        assert "find_spec" in body


class TestCouldNotCheckIsNotAPass:
    """#681's rule: an empty answer must never read as 'confirmed'."""

    @pytest.mark.parametrize("mode", ["runfail", "silent", "pullfail"])
    def test_a_probe_that_cannot_answer_is_unrunnable_not_torch_free(
        self, tmp_path: Path, mode: str
    ):
        v = probe(tmp_path, mode)
        assert v["fail"] == 1
        assert v["unrunnable"] == 1
        assert v["ran"] == 0, "a probe that could not execute did not run"

    def test_the_sentinel_distinguishes_silence_from_absence(self):
        assert "TORCH:" in extract_function("assert_no_torch")


def test_the_probe_does_not_merge_stderr_into_its_answer():
    """Pin the mechanism: a refactor that reintroduces `2>&1` fails here naming the cause."""
    body = extract_function("assert_no_torch")
    probe_src = body[body.index("find_spec") - 400 : body.index("find_spec") + 200]
    assert "2>&1" not in probe_src
    assert "--pull always" not in probe_src


class TestEngineBinary:
    def run(self, tmp_path: Path, mode: str) -> dict[str, int]:
        return verdict(
            run_harness(
                tmp_path,
                mode,
                'assert_engine_binary_runs "engine" "davidamacey/e@sha256:abc" || true',
                ("assert_engine_binary_runs",),
            )
        )

    def test_a_runnable_engine_passes(self, tmp_path: Path):
        v = self.run(tmp_path, "ok")
        assert v["fail"] == 0 and v["engine_wrong"] == 0

    def test_a_wrong_architecture_engine_fails(self, tmp_path: Path):
        v = self.run(tmp_path, "engine-wrongarch")
        assert v["fail"] == 1 and v["engine_wrong"] == 1

    def test_no_verified_digest_is_not_a_pass(self, tmp_path: Path):
        out = run_harness(
            tmp_path,
            "ok",
            'assert_engine_binary_runs "engine" "" || true',
            ("assert_engine_binary_runs",),
        )
        assert verdict(out)["fail"] == 1


class TestEngineRoles:
    def roles(self, tmp_path: Path, mode: str) -> tuple[str, dict[str, int]]:
        out = run_harness(
            tmp_path,
            mode,
            'assert_engine_roles "ot-reltest-fresh" || true',
            ("assert_engine_roles",),
        )
        record = next(
            ln for ln in out.splitlines() if ln.startswith("RECORD engine-roles-reported")
        )
        return record, verdict(out)

    def test_an_engine_that_reports_its_roles_passes(self, tmp_path: Path):
        record, v = self.roles(tmp_path, "ok")
        assert " pass " in record and "jobs.asr" in record
        assert v["fail"] == 0

    @pytest.mark.parametrize("mode", ["norole", "notengine"])
    def test_an_engine_with_no_roles_or_identity_fails(self, tmp_path: Path, mode: str):
        record, v = self.roles(tmp_path, mode)
        assert " fail " in record
        assert v["fail"] == 1

    def test_a_missing_backend_container_is_not_measured_never_a_pass(self, tmp_path: Path):
        record, v = self.roles(tmp_path, "nobackend")
        assert " not-measured " in record
        assert v["fail"] == 1
