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
            _body(text, "fresh_prepare_diar_native_models_dir"),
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


def test_prepare_exports_an_absolute_per_deployment_directory_and_creates_it(tmp_path: Path):
    out = _run(tmp_path, 'fresh_synonyms_prepare; echo "$SEARCH_SYNONYMS_HOST_DIR"')
    exported = Path(out.strip().splitlines()[-1])
    assert exported == (tmp_path / ".fresh" / "audit-1" / "opensearch-synonyms").resolve()
    assert exported.is_dir()


def test_two_deployments_never_share_a_directory(tmp_path: Path):
    one = _run(
        tmp_path,
        'fresh_synonyms_prepare; echo "$SEARCH_SYNONYMS_HOST_DIR"',
        flags="FRESH_FLAG=--fresh; FRESH_NAME=one",
    )
    two = _run(
        tmp_path,
        'fresh_synonyms_prepare; echo "$SEARCH_SYNONYMS_HOST_DIR"',
        flags="FRESH_FLAG=--fresh; FRESH_NAME=two",
    )
    assert one.strip().splitlines()[-1] != two.strip().splitlines()[-1]


def test_a_non_fresh_start_leaves_the_default_directory_alone(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; echo "[${SEARCH_SYNONYMS_HOST_DIR:-unset}]"',
        flags='FRESH_FLAG=""; FRESH_NAME=""',
    )
    assert out.strip() == "[unset]"
    assert not (tmp_path / ".fresh").exists()


def test_a_dry_run_exports_the_path_but_creates_nothing(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; echo "$SEARCH_SYNONYMS_HOST_DIR"',
        flags="FRESH_FLAG=--fresh; FRESH_NAME=one; DRY_RUN_FLAG=--dry-run",
    )
    assert out.strip() == f"{tmp_path.resolve()}/.fresh/one/opensearch-synonyms"
    assert not (tmp_path / ".fresh").exists()


def test_reclaim_removes_the_directory_and_its_empty_deployment_parent(tmp_path: Path):
    out = _run(
        tmp_path,
        'fresh_synonyms_prepare; echo x > "$SEARCH_SYNONYMS_HOST_DIR/ot_synonyms.txt"; '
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


def test_opentr_wires_prepare_before_compose_and_reclaim_on_destroy():
    """The hooks: opentr.sh is at its size cap, so each is an existing line, not a new one."""
    text = OPENTR.read_text(encoding="utf-8")
    assert "fresh_synonyms_reclaim" in _body(text, "fresh_destroy")
    prod = (REPO / "scripts" / "lib" / "fresh-prod.sh").read_text(encoding="utf-8")
    assert "fresh_synonyms_prepare" in _body(prod, "fresh_prod_dispatch")
