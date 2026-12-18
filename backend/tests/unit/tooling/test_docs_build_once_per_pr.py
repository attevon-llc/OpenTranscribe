"""A docs-site PR builds Docusaurus once: the ``docs-build`` pre-push hook in CI's pre-push leg.

It used to build it three times: that hook, ``deploy-docs.yml``'s ``build`` job (a
``pull_request`` trigger added for issue #793) and ``release-validate.yml``'s ``docs`` job.
The two workflow builds keep their real jobs: deploying (push, schedule, manual) and proving a
TAG's docs (tag push, schedule, manual).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO / ".github" / "workflows"


def _load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]
    assert isinstance(on, dict)
    return on


def test_deploy_docs_builds_only_to_deploy() -> None:
    triggers = _triggers(_load("deploy-docs.yml"))
    assert "pull_request" not in triggers
    assert {"push", "schedule", "workflow_dispatch"} <= set(triggers)


def test_release_validate_builds_docs_for_tags_not_prs() -> None:
    job = _load("release-validate.yml")["jobs"]["docs"]
    assert job["if"] == "github.event_name != 'pull_request'"


def test_the_one_pr_build_is_the_pre_push_hook_ci_runs() -> None:
    config = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [h for repo in config["repos"] for h in repo["hooks"] if h["id"] == "docs-build"]
    assert len(hooks) == 1 and hooks[0]["stages"] == ["pre-push"]
    assert hooks[0]["entry"] == "scripts/build/docs-build.sh"
    push = next(
        s
        for s in _load("pre-commit.yml")["jobs"]["pre-commit-stage"]["steps"]
        if s.get("name") == "Run pre-commit (pre-push stage)"
    )
    assert "docs-build" not in push["env"]["SKIP"], "CI's pre-push leg must not skip it"
