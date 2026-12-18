"""Pre-commit hooks that run a tool must pin the same version as ``requirements-dev.txt``.

A hook ``rev`` that lags the dev pin makes the commit gate and ``backend/venv`` disagree about
what is a finding (and what ``ruff format`` rewrites), so a tree that is green locally goes red
in the other place. Companion to ``test_precommit_mypy_env_parity.py``, which covers mypy.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
HOOK_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
REQUIREMENTS_DEV = REPO_ROOT / "backend" / "requirements-dev.txt"
#: requirements-dev.txt includes it; import-linter is pinned there because CI needs it too.
REQUIREMENTS_TEST = REPO_ROOT / "backend" / "requirements-test.txt"

RUFF_REPO = "https://github.com/astral-sh/ruff-pre-commit"


def _dev_pin(text: str, package: str) -> str:
    match = re.search(rf"^{re.escape(package)}==([^\s#;]+)", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{package}== pin not found in requirements-dev.txt")
    return match.group(1)


def _ruff_hook_rev(config: dict[str, Any]) -> str:
    for repo in config["repos"]:
        if repo.get("repo") == RUFF_REPO:
            return str(repo["rev"])
    raise AssertionError("ruff-pre-commit repo not found in .pre-commit-config.yaml")


def _import_linter_dependencies(config: dict[str, Any]) -> list[str]:
    for repo in config["repos"]:
        for hook in repo.get("hooks", []):
            if hook.get("id") == "import-linter":
                return [str(d) for d in hook.get("additional_dependencies", [])]
    raise AssertionError("import-linter hook not found in .pre-commit-config.yaml")


def _hook_dependencies(config: dict[str, Any], hook_id: str) -> list[str]:
    for repo in config["repos"]:
        for hook in repo.get("hooks", []):
            if hook.get("id") == hook_id:
                return [str(d) for d in hook.get("additional_dependencies", [])]
    raise AssertionError(f"{hook_id} hook not found in .pre-commit-config.yaml")


def _load() -> tuple[dict[str, Any], str]:
    return yaml.safe_load(HOOK_CONFIG.read_text()), REQUIREMENTS_DEV.read_text()


def test_ruff_hook_rev_equals_requirements_dev_pin() -> None:
    config, req = _load()
    assert _ruff_hook_rev(config) == f"v{_dev_pin(req, 'ruff')}"


def test_import_linter_hook_dependency_is_exact_dev_pin() -> None:
    config, _ = _load()
    assert _import_linter_dependencies(config) == [
        f"import-linter=={_dev_pin(REQUIREMENTS_TEST.read_text(), 'import-linter')}"
    ]


def test_ruff_ratchet_hook_uses_the_exact_dev_pin() -> None:
    # The ratchet guard runs ruff itself and refuses any other version; its hook env must
    # carry the pin the venv carries, or the guard passes locally and fails in CI.
    config, req = _load()
    assert _hook_dependencies(config, "guard-ruff-ratchet") == [f"ruff=={_dev_pin(req, 'ruff')}"]


def test_ruff_ratchet_guard_demands_the_exact_dev_pin() -> None:
    # The guard compares `ruff --version` with its own PINNED_RUFF constant, a third copy of the
    # pin: bumping the dev pin and the hook but not the constant makes the guard refuse every run.
    source = (REPO_ROOT / "scripts" / "guards" / "check_ruff_ratchet.py").read_text()
    match = re.search(r"^PINNED_RUFF = '([^']+)'", source, re.MULTILINE)
    assert match is not None, "PINNED_RUFF constant not found in check_ruff_ratchet.py"
    assert match.group(1) == _dev_pin(REQUIREMENTS_DEV.read_text(), "ruff")


def test_vulture_hook_uses_the_exact_dev_pin() -> None:
    # check_vulture.py refuses any other vulture version; its hook env must carry the dev pin.
    config, req = _load()
    assert _hook_dependencies(config, "guard-vulture") == [f"vulture=={_dev_pin(req, 'vulture')}"]


def test_checkers_detect_a_mismatch() -> None:
    config = {
        "repos": [
            {"repo": RUFF_REPO, "rev": "v0.1.0", "hooks": [{"id": "ruff"}]},
            {
                "repo": "local",
                "hooks": [
                    {"id": "import-linter", "additional_dependencies": ["import-linter>=2.0"]}
                ],
            },
        ]
    }
    assert _ruff_hook_rev(config) != "v0.16.7"
    assert _import_linter_dependencies(config) != ["import-linter==2.15"]
    assert _dev_pin("ruff==0.16.7  # x\n", "ruff") == "0.16.7"
    stale = {
        "repos": [
            {"repo": "local", "hooks": [{"id": "h", "additional_dependencies": ["ruff==0.1"]}]}
        ]
    }
    assert _hook_dependencies(stale, "h") != ["ruff==0.16.7"]
    with pytest.raises(AssertionError):
        _hook_dependencies(stale, "missing")


def test_deptry_hook_uses_the_exact_dev_pin() -> None:
    config, req = _load()
    assert _hook_dependencies(config, "guard-deptry") == [f"deptry=={_dev_pin(req, 'deptry')}"]


def test_engine_proto_drift_hook_uses_the_exact_dev_pin() -> None:
    # gen-engine-proto.sh refuses any grpcio-tools but the dev pin (another version generates
    # different stubs, which would read as drift); the hook env must carry exactly that pin.
    config, req = _load()
    assert _hook_dependencies(config, "engine-proto-drift") == [
        f"grpcio-tools=={_dev_pin(req, 'grpcio-tools')}"
    ]


@pytest.mark.parametrize(
    ("hook_id", "package"),
    [
        ("guard-yaml-lint", "yamllint"),
        ("guard-sql-lint", "sqlfluff"),
        ("guard-shell-dead-code", "shellcheck-py"),
    ],
)
def test_lint_ratchet_hooks_use_the_exact_dev_pin(hook_id: str, package: str) -> None:
    # Each ratchet runs its tool itself and refuses any version but the dev pin (its PINNED
    # constant); the hook env must carry exactly that pin or the guard refuses every CI run.
    config, req = _load()
    assert _hook_dependencies(config, hook_id) == [f"{package}=={_dev_pin(req, package)}"]


def test_shellcheck_hook_rev_equals_the_dead_code_ratchet_pin() -> None:
    # The shellcheck hook and guard-shell-dead-code must run one ShellCheck release: the hook
    # repository's tags are the shellcheck-py versions (v0.12.0.1).
    config, req = _load()
    revs = [
        str(r["rev"])
        for r in config["repos"]
        if r.get("repo") == "https://github.com/shellcheck-py/shellcheck-py"
    ]
    assert revs == [f"v{_dev_pin(req, 'shellcheck-py')}"]
