"""The prettier pre-commit hook and ``frontend/package.json`` must pin the same prettier.

``.pre-commit-config.yaml`` runs prettier as a local ``language: node`` hook whose
``additional_dependencies`` pin one ``prettier@X.Y.Z`` (``pre-commit/mirrors-prettier``, the earlier
home of the hook, is archived), one ``prettier-plugin-svelte@X.Y.Z`` and its ``svelte`` peer.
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

REPO_ROOT = Path(__file__).resolve().parents[4]


PLUGIN = "prettier-plugin-svelte"


def _hook(config: dict[str, Any]) -> dict[str, Any]:
    """The one ``prettier`` hook of ``config``."""
    hooks = [h for r in config["repos"] for h in r.get("hooks", []) if h.get("id") == "prettier"]
    assert len(hooks) == 1, f"expected one prettier hook, found {len(hooks)}"
    return dict(hooks[0])


def _hook_pin(config: dict[str, Any], package: str = "prettier") -> str:
    """The single ``<package>@X`` pin of the ``prettier`` hook in ``config``."""
    prefix = f"{package}@"
    pins = [d for d in _hook(config).get("additional_dependencies", []) if d.startswith(prefix)]
    assert len(pins) == 1, f"the prettier hook must pin exactly one {prefix}X.Y.Z, got {pins}"
    return str(pins[0]).removeprefix(prefix)


def _hook_config() -> dict[str, Any]:
    text = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    return dict(yaml.safe_load(text))


def _hook_rev(package: str = "prettier") -> str:
    return _hook_pin(_hook_config(), package)


def _frontend_json(name: str) -> dict[str, Any]:
    return dict(json.loads((REPO_ROOT / "frontend" / name).read_text(encoding="utf-8")))


def _frontend_pin(package: str = "prettier") -> str:
    pin = _frontend_json("package.json").get("devDependencies", {}).get(package)
    assert isinstance(pin, str) and pin, (
        f"frontend/package.json has no {package} devDependency, so `npx prettier` floats"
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


def test_svelte_plugin_matches_the_hook_pin():
    """The hook and ``npm run format`` format a ``.svelte`` file with the same plugin release."""
    pin = _frontend_pin(PLUGIN)
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin), f"{PLUGIN} must be an exact version: {pin!r}"
    assert pin == _hook_rev(PLUGIN), (
        f"frontend/package.json {PLUGIN} and the prettier hook's {PLUGIN}@ pin differ; bump both"
    )


def test_hook_svelte_peer_is_the_locked_svelte():
    """The plugin parses with the ``svelte`` beside it, so the hook's is the one the app locks."""
    locked = _frontend_json("package-lock.json")["packages"]["node_modules/svelte"]["version"]
    assert _hook_rev("svelte") == locked, (
        "the prettier hook's svelte@ pin and frontend/package-lock.json's svelte differ; bump both"
    )


def test_hook_takes_svelte_files_and_loads_the_plugin_from_its_own_environment():
    hook = _hook(_hook_config())
    assert "svelte" in hook["types_or"]
    assert f"lib/node_modules/{PLUGIN}/plugin.js" in hook["entry"]


def test_prettierrc_does_not_name_the_plugin():
    """A plugin named there is resolved from ``frontend/node_modules``.

    CI's hook job has no ``frontend/node_modules``; prettier then fails on every frontend file,
    not only on ``.svelte`` (measured 2026-12-17: "Cannot find package 'prettier-plugin-svelte'"
    on a ``.ts`` file). The hook and the ``format`` scripts pass ``--plugin`` instead.
    """
    assert "plugins" not in _frontend_json(".prettierrc")
    scripts = _frontend_json("package.json")["scripts"]
    assert f"--plugin {PLUGIN}" in scripts["format"]
    assert f"--plugin {PLUGIN}" in scripts["format:check"]
