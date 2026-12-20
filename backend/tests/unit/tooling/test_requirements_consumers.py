"""Every requirements file has a consumer, and CI installs the shipped pins themselves (DEP-2).

``backend/requirements-ci.txt`` was a 120-line hand copy of ``requirements.txt`` for GitHub
Actions. Its header said "KEEP IN SYNC" and it had already lost 9 of the pins it copied, so CI
resolved those packages itself and tested a program the image does not ship. The rules here:

- a requirements file nobody installs cannot be added, and a consumer cannot stop naming its file;
- a workflow installs ``requirements.txt`` plus ``requirements-test.txt`` and nothing else, and
  the test file never repeats a pin of ``requirements.txt``;
- every developer-only pin names the hook, script or test that needs it (deptry's dev group is
  never checked for unused packages, which is how ``black`` outlived its last user).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND = REPO_ROOT / "backend"

#: requirements file -> the files that install it, each with the text that does so.
CONSUMERS: dict[str, tuple[tuple[str, str], ...]] = {
    "backend/requirements.txt": (
        ("backend/Dockerfile.prod", "ARG REQUIREMENTS=requirements.txt"),
        ("backend/requirements-dev.txt", "-r requirements.txt"),
    ),
    "backend/requirements-lite.txt": (
        ("backend/Dockerfile.prod", "-r ${REQUIREMENTS}"),
        # The lite leg builds the Bake target "lite", whose args carry the file (next entry).
        (
            "scripts/lib/component-builds.sh",
            'build_one_leg "${component}" "${REPO_BACKEND_LITE}" "lite"',
        ),
        ("scripts/build/docker-bake.hcl", 'REQUIREMENTS = "requirements-lite.txt"'),
    ),
    "backend/requirements-test.txt": (
        ("backend/Dockerfile.test", "-r /tmp/requirements-test.txt"),
        ("backend/requirements-dev.txt", "-r requirements-test.txt"),
        (".github/workflows/pre-commit.yml", "-r backend/requirements-test.txt"),
    ),
    "backend/requirements-dev.txt": (
        ("backend/Dockerfile.test", "COPY --chown=appuser:appuser requirements-dev.txt"),
        ("scripts/guards/check-venv-drift.py", "'requirements-dev.txt'"),
    ),
    # Installed by hand into a host venv, never by an image or a workflow (licence boundary).
    "backend/requirements-eval.txt": (
        ("scripts/lib/bench-rag.sh", "pip install -r backend/requirements-eval.txt"),
    ),
    "backend/requirements-eval-judge.txt": (
        (
            "backend/tests/eval/harness/faithfulness_judge.py",
            "pip install -r backend/requirements-eval-judge.txt",
        ),
    ),
}

#: Requirements files of standalone host tools: each is installed into its own venv by the
#: command in the named file, and holds no pin of the backend.
STANDALONE: dict[str, tuple[str, str]] = {
    "scripts/bench/perf/load/requirements.txt": (
        "scripts/bench/perf/load/requirements.txt",
        "pip install -r scripts/bench/perf/load/requirements.txt",
    ),
    "scripts/bench/live_goldens/requirements-goldens.txt": (
        "scripts/bench/live_goldens/requirements-goldens.txt",
        "requirements-goldens.txt",
    ),
    "scripts/bench/model_parity/requirements-datasets.txt": (
        "scripts/bench/model_parity/requirements-datasets.txt",
        "requirements-datasets.txt",
    ),
    # Hash-checked pytest wheels the v0.7.0 oracle wrapper downloads for its own PYTHONPATH.
    "scripts/bench/v070-oracle/pytest-requirements.txt": (
        "scripts/bench/run-in-v070.sh",
        'pip_get() { "${pip[@]}" download --require-hashes --no-deps --only-binary :all: -r "$requirements"',
    ),
}

#: The only files a workflow may ``pip install -r``. CI is the shipped pins plus the test tooling.
CI_INSTALLABLE = ("backend/requirements.txt", "backend/requirements-test.txt")

#: developer-only pin -> (file, text) that proves a hook, script or test needs it, or
#: ``("via", parent)`` for a pinned transitive package of another developer pin.
DEV_PIN_CONSUMERS: dict[str, tuple[str, str]] = {
    "ruff": (".pre-commit-config.yaml", "astral-sh/ruff-pre-commit"),
    "mypy": (".pre-commit-config.yaml", "mirrors-mypy"),
    "mypy-extensions": ("via", "mypy"),
    "vulture": (".pre-commit-config.yaml", "vulture=="),
    "deptry": (".pre-commit-config.yaml", "deptry=="),
    "yamllint": ("scripts/guards/check_yaml_lint.py", "yamllint"),
    "sqlfluff": ("scripts/guards/check_sql_lint.py", "sqlfluff"),
    "libcst": ("scripts/dev/move_map/python_refs.py", "libcst"),
    "shellcheck-py": ("scripts/guards/check_shell_dead_code.py", "shellcheck"),
    "grpcio-tools": ("scripts/build/gen-engine-proto.sh", "grpcio-tools=="),
    "mutmut": ("backend/pyproject.toml", "[tool.mutmut]"),
    "pytest-playwright": ("scripts/test/e2e/run-e2e.sh", "playwright"),
    "axe-playwright-python": ("backend/tests/e2e/a11y_lib.py", "axe_playwright_python"),
    "pre-commit": ("scripts/dev/safe-precommit.sh", "pre-commit"),
    "nodeenv": ("via", "pre-commit"),
    "identify": ("backend/tests/unit/tooling/test_precommit_i18n_locale_hook.py", "identify"),
    "types-passlib": (".pre-commit-config.yaml", "types-passlib=="),
    "types-python-dateutil": (".pre-commit-config.yaml", "types-python-dateutil=="),
    "types-pyyaml": (".pre-commit-config.yaml", "types-PyYAML=="),
    "packaging": ("backend/tests/unit/tooling/test_dependabot_yml_validity.py", "packaging"),
    "pillow": ("scripts/lib/visual_baseline_report.py", "PIL"),
    "playwright": ("scripts/release/warm_frontend.py", "playwright"),
    "python-slugify": ("backend/tests/e2e/trace_capture.py", "slugify"),
    "nvidia-ml-py": ("scripts/bench/bench_parallel/gpu_telemetry.py", "pynvml"),
    "pytest-testmon": ("scripts/test/run-backend-tests.sh", "testmon"),
    "pip-licenses": ("scripts/security/generate-sbom-report.py", "pip-licenses-all.json"),
    "defusedxml": ("scripts/guards/check-docs-live.py", "from defusedxml.ElementTree import"),
}

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==", re.MULTILINE)
_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b[^\n]*")
_DASH_R = re.compile(r"(?:-r|--requirement)[ =]+(\S+)")


def _pins(rel: str) -> set[str]:
    """Normalised names of the ``==`` pins a requirements file declares itself."""
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    return {name.lower().replace("_", "-").replace(".", "-") for name in _PIN.findall(text)}


def _tracked_requirements() -> set[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "*requirements*.txt"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {line for line in out.splitlines() if (REPO_ROOT / line).is_file()}


def _ci_installed() -> dict[str, set[str]]:
    """requirements file -> the workflows whose ``pip install`` lines name it."""
    found: dict[str, set[str]] = {}
    for workflow in sorted((REPO_ROOT / ".github").rglob("*.y*ml")):
        for line in _PIP_INSTALL.findall(workflow.read_text(encoding="utf-8")):
            for rel in _DASH_R.findall(line):
                found.setdefault(rel, set()).add(workflow.name)
    return found


def test_every_requirements_file_has_a_listed_consumer() -> None:
    listed = set(CONSUMERS) | set(STANDALONE)
    tracked = _tracked_requirements()
    assert tracked == listed, (
        f"no consumer listed for {sorted(tracked - listed)}; "
        f"listed but gone {sorted(listed - tracked)}. A requirements file nothing installs "
        "is deleted, not kept; a new one names who installs it in CONSUMERS."
    )


@pytest.mark.parametrize(
    ("requirements", "consumer", "needle"),
    [(req, path, needle) for req, rows in CONSUMERS.items() for path, needle in rows]
    + [(req, path, needle) for req, (path, needle) in STANDALONE.items()],
)
def test_each_consumer_still_installs_its_file(
    requirements: str, consumer: str, needle: str
) -> None:
    text = (REPO_ROOT / consumer).read_text(encoding="utf-8")
    assert needle in text, f"{consumer} no longer installs {requirements} ({needle!r} is gone)"


def test_workflows_install_only_the_shipped_pins_and_the_test_tooling() -> None:
    installed = _ci_installed()
    assert installed, "no workflow installs a requirements file: the scan found nothing"
    extra = {rel: sorted(names) for rel, names in installed.items() if rel not in CI_INSTALLABLE}
    assert not extra, (
        f"a workflow installs {extra}. CI installs {' and '.join(CI_INSTALLABLE)} only: "
        "a separate CI list is a hand copy of requirements.txt that drifts from the image."
    )
    assert "backend/requirements.txt" in installed, "no workflow installs the shipped pins"


def test_no_file_installed_beside_requirements_txt_repeats_one_of_its_pins() -> None:
    """One home per pin: CI and the test image install these files on top of requirements.txt."""
    shipped = _pins("backend/requirements.txt")
    repeated = {
        rel: sorted(_pins(rel) & shipped)
        for rel in {*_ci_installed(), "backend/requirements-test.txt"}
        - {"backend/requirements.txt"}
        if (REPO_ROOT / rel).is_file() and _pins(rel) & shipped
    }
    assert not repeated, f"pins of requirements.txt repeated by hand: {repeated}"


def test_every_dev_only_pin_names_its_consumer() -> None:
    dev = _pins("backend/requirements-dev.txt")
    assert dev == set(DEV_PIN_CONSUMERS), (
        f"dev pins with no consumer row: {sorted(dev - set(DEV_PIN_CONSUMERS))}; "
        f"rows with no pin: {sorted(set(DEV_PIN_CONSUMERS) - dev)}"
    )
    missing = []
    for name, (where, needle) in DEV_PIN_CONSUMERS.items():
        if where == "via":
            if needle not in dev:
                missing.append(f"{name}: its parent {needle} is no longer pinned")
        elif needle not in (REPO_ROOT / where).read_text(encoding="utf-8"):
            missing.append(f"{name}: {where} no longer mentions {needle!r}")
    assert not missing, f"developer-only packages nothing uses: {missing}"
