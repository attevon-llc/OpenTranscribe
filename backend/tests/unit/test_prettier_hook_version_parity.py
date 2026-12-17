"""The prettier pre-commit hook and ``frontend/package.json`` must pin the same prettier.

``.pre-commit-config.yaml`` runs prettier as a local ``language: node`` hook whose
``additional_dependencies`` pin one ``prettier@X.Y.Z`` (``pre-commit/mirrors-prettier``, the earlier
home of the hook, is archived).
With no prettier in ``frontend/package.json``, ``npx prettier`` fetched the newest release, which
lays out multi-value custom properties differently; on 2026-11-11 that reformatted three global
stylesheets, the hook then reverted them, and the commit failed for reasons unrelated to the change.

Pinning prettier in the frontend to exactly the hook's version makes ``npx prettier`` and the hook
the same formatter. This test keeps the two pins equal, so one is never bumped without the other.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def _hook_pin(config: dict[str, Any]) -> str:
    """The single ``prettier@X`` pin of the ``prettier`` hook in ``config``."""
    hooks = [h for r in config["repos"] for h in r.get("hooks", []) if h.get("id") == "prettier"]
    assert len(hooks) == 1, f"expected one prettier hook, found {len(hooks)}"
    pins = [d for d in hooks[0].get("additional_dependencies", []) if d.startswith("prettier@")]
    assert len(pins) == 1, f"the prettier hook must pin exactly one prettier@X.Y.Z, got {pins}"
    return str(pins[0]).removeprefix("prettier@")


def _hook_rev() -> str:
    text = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    return _hook_pin(yaml.safe_load(text))


def _frontend_pin() -> str:
    package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    pin = package.get("devDependencies", {}).get("prettier")
    assert isinstance(pin, str) and pin, (
        "frontend/package.json has no prettier devDependency, so `npx prettier` floats"
    )
    return pin


def test_frontend_prettier_is_pinned_exactly():
    pin = _frontend_pin()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin), (
        f"prettier must be an exact version, not a range: {pin!r}. A range lets npm resolve a "
        "newer prettier than the hook runs."
    )


def test_frontend_prettier_matches_the_hook_rev():
    assert _frontend_pin() == _hook_rev(), (
        "frontend/package.json prettier and the prettier hook's prettier@ pin differ; bump both"
    )


def _config(deps: list[str]) -> dict[str, Any]:
    hook = {"id": "prettier", "additional_dependencies": deps}
    return {"repos": [{"repo": "local", "hooks": [hook]}]}


def test_hook_pin_reader_reads_the_pin():
    assert _hook_pin(_config(["prettier@3.1.0"])) == "3.1.0"


@pytest.mark.parametrize(
    "deps", [[], ["prettier@3.1.0", "prettier@3.2.0"], ["prettier-plugin-svelte@3.0.0"]]
)
def test_hook_pin_reader_rejects_a_missing_or_ambiguous_pin(deps):
    with pytest.raises(AssertionError, match="exactly one prettier@"):
        _hook_pin(_config(deps))
