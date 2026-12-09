"""A ``--fresh`` stack gets its OWN synonym rule directory (#1076 SQ-L, issue #347 class).

``docker-compose.yml`` binds ``SEARCH_SYNONYMS_HOST_DIR`` read-write into ``backend`` and
read-only into OpenSearch. A host bind is not namespaced by the compose project, so a fresh stack
that inherited the default would write the LIVE stack's rule file. ``scripts/lib/fresh-synonyms.sh``
points a fresh stack at ``.fresh/<name>/opensearch-synonyms``, creates it BEFORE compose runs (a
missing bind source is created root-owned by dockerd and the backend cannot write it) and removes
it on ``fresh-destroy``. The real function bodies are run, not retyped.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OPENTR = REPO / "opentr.sh"
LIB = REPO / "scripts" / "lib" / "fresh-synonyms.sh"


def _body(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _run(
    tmp_path: Path, script: str, *, flags: str = 'FRESH_FLAG="--fresh"; FRESH_NAME="Audit 1"'
) -> str:
    text = OPENTR.read_text(encoding="utf-8")
    overlay = re.search(r'^FRESH_OVERLAY_DIR=".*"$', text, re.MULTILINE)
    assert overlay
    preamble = "\n".join(
        [
            "set -e",
            overlay.group(0),
            _body(text, "fresh_sanitize_name"),
            _body(text, "fresh_prepare_owned_dir"),
            f'source "{LIB}"',
            flags,
        ]
    )
    bash = shutil.which("bash") or "/bin/bash"
    # No docker on PATH: ownership falls back to chown, which a non-root test may not manage;
    # the helper then warns and carries on, which is not what these tests assert.
    result = subprocess.run(
        [bash, "-c", f"{preamble}\n{script}"],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_a_fresh_stack_gets_a_directory_under_its_own_name(tmp_path: Path):
    out = _run(tmp_path, 'fresh_synonyms_dir "My Test Run!"')
    assert out.strip() == ".fresh/my-test-run/opensearch-synonyms"


def test_prepare_creates_the_directory_and_an_overlay_chain_flag_for_it(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; fresh_synonyms_chain "audit-1"',
    )
    assert out == " -f .fresh/audit-1/synonyms.yml"
    assert (tmp_path / ".fresh" / "audit-1" / "opensearch-synonyms").is_dir()


def test_two_deployments_never_share_a_directory(tmp_path: Path):
    for name in ("one", "two"):
        _run(tmp_path, "fresh_synonyms_prepare", flags=f"FRESH_FLAG=--fresh; FRESH_NAME={name}")
    overlays = [
        (tmp_path / ".fresh" / name / "synonyms.yml").read_text(encoding="utf-8")
        for name in ("one", "two")
    ]
    assert overlays[0] != overlays[1]
    assert "/.fresh/one/opensearch-synonyms:" in overlays[0]
    assert "/.fresh/two/opensearch-synonyms:" in overlays[1]


def test_a_non_fresh_start_adds_nothing_to_the_chain(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; fresh_synonyms_chain ""; echo "[end]"',
        flags='FRESH_FLAG=""; FRESH_NAME=""',
    )
    assert out.strip() == "[end]"
    assert not (tmp_path / ".fresh").exists()


def test_a_dry_run_creates_nothing_and_adds_nothing(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; fresh_synonyms_chain one; echo "[end]"',
        flags="FRESH_FLAG=--fresh; FRESH_NAME=one; DRY_RUN_FLAG=--dry-run",
    )
    assert out.strip() == "[end]"
    assert not (tmp_path / ".fresh").exists()


def test_reclaim_removes_the_directory_and_its_empty_deployment_parent(tmp_path: Path):
    out = _run(
        tmp_path,
        "fresh_synonyms_prepare; echo x > .fresh/audit-1/opensearch-synonyms/ot_synonyms.txt; "
        'fresh_synonyms_reclaim "audit-1"; ls -A .fresh 2>/dev/null | wc -l',
    )
    assert out.strip().splitlines()[-1] == "0"


def test_reclaim_leaves_a_parent_that_still_holds_other_state(tmp_path: Path):
    out = _run(
        tmp_path,
        "fresh_synonyms_prepare; mkdir -p .fresh/audit-1/diar-native-models; "
        'fresh_synonyms_reclaim "audit-1"; ls .fresh/audit-1',
    )
    assert out.strip().splitlines()[-1] == "diar-native-models"


# ---- every fresh command that reaches compose must carry the fresh stack's own directory ----------


def _run_command(tmp_path: Path, command: str) -> str:
    """Start-side prepare for fresh deployment ``x``, then run the REAL ``command`` against it.

    ``docker`` is a stub that prints its argv, so what a command would have handed compose is
    what is asserted. The functions are the real ones: opentr.sh's resolver and chain builder,
    scripts/lib/restart-services.sh's ``restart_backend``.
    """
    text = OPENTR.read_text(encoding="utf-8")
    wanted = (
        "fresh_project_name",
        "fresh_aux_file",
        "fresh_read_aux",
        "fresh_compose_chain",
        "restart_resolve_target",
        "restart_compose",
        "restart_all",
    )
    script = "\n".join(
        [
            'docker() { echo "DOCKER ${COMPOSE_PROJECT_NAME:-none} $*"; }',
            "OT_STOP_GRACE_GPU=1",
            f'source "{REPO / "scripts" / "lib" / "restart-services.sh"}"',
            # restart_backend / restart_all relink a --fresh engine's models first; sourced
            # for real so the restart path under test is the one opentr.sh runs.
            f'source "{REPO / "scripts" / "lib" / "engine-overlay.sh"}"',
            *(_body(text, name) for name in wanted),
            "mkdir -p .fresh; : > .fresh/x.yml",
            "FRESH_FLAG=--fresh; FRESH_NAME=x; fresh_synonyms_prepare",
            command,
        ]
    )
    return _run(tmp_path, script, flags="true")


def test_restart_all_on_a_fresh_stack_carries_its_synonyms_directory(tmp_path: Path):
    out = _run_command(tmp_path, "restart_all --fresh x")
    assert re.search(r"DOCKER otfresh-x .*-f \.fresh/x/synonyms\.yml .*restart", out), out


def test_restart_backend_and_only_carry_it_too(tmp_path: Path):
    out = _run_command(
        tmp_path, "restart_backend --fresh x; restart_backend --only backend --fresh x"
    )
    lines = [line for line in out.splitlines() if " restart " in line]
    assert len(lines) >= 2
    assert all("-f .fresh/x/synonyms.yml" in line for line in lines), out


def test_the_overlay_replaces_both_default_mounts_with_the_deployment_directory(tmp_path: Path):
    _run(tmp_path, "fresh_synonyms_prepare")
    overlay = (tmp_path / ".fresh" / "audit-1" / "synonyms.yml").read_text(encoding="utf-8")
    absolute = tmp_path.resolve() / ".fresh" / "audit-1" / "opensearch-synonyms"
    assert f"{absolute}:/usr/share/opensearch/config/analysis:ro" in overlay
    assert f"{absolute}:/search-synonyms" in overlay


def test_reclaim_removes_the_overlay_too(tmp_path: Path):
    out = _run(
        tmp_path,
        "fresh_synonyms_prepare; fresh_synonyms_reclaim audit-1; ls -A .fresh 2>/dev/null | wc -l",
    )
    assert out.strip().splitlines()[-1] == "0"


def test_opentr_wires_prepare_before_compose_and_reclaim_on_destroy():
    """The hooks: opentr.sh is at its size cap, so each is an existing line, not a new one."""
    text = OPENTR.read_text(encoding="utf-8")
    assert "fresh_synonyms_reclaim" in _body(text, "fresh_destroy")
    prod = (REPO / "scripts" / "lib" / "fresh-prod.sh").read_text(encoding="utf-8")
    assert "fresh_synonyms_prepare" in _body(prod, "fresh_prod_dispatch")
    # The two places a fresh chain is assembled: `start` and every other fresh command.
    assert "fresh_synonyms_chain" in _body(text, "fresh_compose_chain")
    assert re.search(r"COMPOSE_FILES=.*-f \$FRESH_OVERLAY\$\(fresh_synonyms_chain", text)
