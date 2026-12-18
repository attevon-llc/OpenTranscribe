"""``run-dev-tests.sh`` starts the stack ONCE, with the union of every flag the run needs.

The phase overlays, ``--with-gpu-scale``'s ``--gpu-scale`` and the pipeline smoke's
``--with-llm-test`` were three separate ``opentr.sh start dev`` calls. Each recreated the app
services with only its own flag, so a later start dropped the env an earlier overlay patched in
(the defect ``setup_overlays`` documents) and the stack was recreated up to three times. The real
``setup_overlays`` is extracted from the library and driven with ``start_stack_or_die`` stubbed.
"""

from __future__ import annotations

import re
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
LIB = REPO / "scripts" / "lib" / "dev-test-overlays.sh"
RUNNER = REPO / "scripts" / "test" / "run-dev-tests.sh"


def _starts(
    needed: list[str], to_start: list[str], extra: list[str], *, no_overlays: bool = False
) -> list[str]:
    script = textwrap.dedent(
        f"""
        set -uo pipefail
        eval "$(sed -n '/^setup_overlays()/,/^}}/p' '{LIB}')"
        YELLOW=''; NC=''
        NO_OVERLAYS={"true" if no_overlays else "false"}
        OVERLAYS_NEEDED=({" ".join(needed)})
        OVERLAYS_ALREADY_UP=()
        OVERLAYS_STARTED_BY_US=()
        declare -A OVERLAY_SERVICE=([mock-llm]=mock-llm [mock-asr]=mock-asr) OVERLAY_CONTAINER=()
        detect_overlay_state() {{ OVERLAYS_TO_START=({" ".join(to_start)}); }}
        reconcile_auth_config() {{ :; }}
        seed_ldap_fixture_users() {{ :; }}
        overlay_container_name() {{ :; }}
        start_stack_or_die() {{ shift 2; echo "START $*"; }}
        setup_overlays {" ".join(extra)}
        """
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30, check=False
    )
    assert "unbound variable" not in out.stderr, out.stderr
    return [ln for ln in out.stdout.splitlines() if ln.startswith("START")]


def test_overlays_gpu_scale_and_llm_test_come_up_in_one_start() -> None:
    starts = _starts(["mock-llm"], ["mock-llm"], ["--gpu-scale", "--with-llm-test"])
    assert starts == ["START --with-mock-llm --gpu-scale --with-llm-test"]


def test_an_extra_flag_still_carries_the_overlays_that_are_already_up() -> None:
    starts = _starts(["mock-asr"], [], ["--gpu-scale"])
    assert starts == ["START --with-mock-asr --gpu-scale"]


def test_extra_flags_alone_start_once() -> None:
    assert _starts([], [], ["--with-llm-test"]) == ["START --with-llm-test"]
    assert _starts(["mock-llm"], [], ["--gpu-scale"], no_overlays=True) == ["START --gpu-scale"]


def test_nothing_to_start_starts_nothing() -> None:
    assert _starts(["mock-llm"], [], []) == []
    assert _starts([], [], []) == []


def test_the_runner_has_one_start_point_and_no_vllm_poll() -> None:
    text = RUNNER.read_text(encoding="utf-8")
    live = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert "start_stack_or_die" not in live, "every start goes through setup_overlays"
    assert len(re.findall(r"^\s*setup_overlays\b", live, re.M)) == 1
    assert "/v1/models" not in live, "`up --wait` already waits for llm-test-vllm's healthcheck"
