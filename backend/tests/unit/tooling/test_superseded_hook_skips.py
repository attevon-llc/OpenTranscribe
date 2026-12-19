"""Commit-stage hooks skipped in CI must be fully covered by a push-stage hook.

``.github/workflows/pre-commit.yml`` runs BOTH stages on the same tree (separate matrix
legs), so the commit-stage leg skips hooks the push-stage leg supersedes via ``SKIP``
(https://pre-commit.com/#temporarily-disabling-hooks). Each skipped id must appear in
``SUPERSEDED`` and the superseding hook must check the same files with the same script,
minus only the narrowing flags allow-listed here.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pre-commit.yml"

#: skipped commit-stage hook -> (superseding push-stage hook, narrowing tokens only the skipped one has)
SUPERSEDED: dict[str, tuple[str, set[str]]] = {
    "frontend-check": ("frontend-build", {"--check-only", "--related-only"}),
    "bandit": ("bandit-recursive", set()),
    # narrowing = text removed from the skipped entry; staged tier passes the file list through "$@"; the whole-tree tier takes none
    "guard-stylelint-staged": ("guard-stylelint", {' "$@"\' --'}),
    # same script both tiers: the commit tier is handed the staged files, the tree tier walks the tree
    "guard-suppressions": ("guard-suppressions-tree", set()),
}

#: commit-stage hook that is vacuous under ``--all-files`` -> (where the real check runs in the
#: workflow, a push-stage hook id or a text the workflow must contain).
VACUOUS: dict[str, tuple[str, str]] = {
    "gitleaks": ("hook", "gitleaks-tree"),
    "check-parity-ledger": ("step", "check_parity_ledger.py --merge-base"),
}

#: hook id skipped in BOTH legs because another workflow runs the same entry over the whole tree.
SEAM_GUARD = {"guard-naming-leaks": ("guard-naming-leaks-tree", ".github/workflows/seam-guard.yml")}

#: superseding push-stage hook -> {token only it carries: the push-stage hook that does that work}.
#: frontend-build passes --no-eslint because guard-eslint-ratchet lints the same tree in the same
#: stage (fails on every eslint error, ratchets warnings): one eslint run per push, not two.
WIDENED: dict[str, dict[str, str]] = {
    "frontend-build": {"--no-eslint": "guard-eslint-ratchet"},
}


def _hooks(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [h for repo in config["repos"] for h in repo["hooks"]]


def _find(hooks: list[dict[str, Any]], hook_id: str, stage: str) -> dict[str, Any]:
    for h in hooks:
        if (h["id"] == hook_id or h.get("alias") == hook_id) and stage in h.get(
            "stages", ["pre-commit"]
        ):  # default_stages
            return h
    raise AssertionError(f"no {stage} hook {hook_id!r}")


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout.splitlines()


def _check(config: dict[str, Any], skip_ids: list[str], files: list[str]) -> list[str]:
    hooks = _hooks(config)
    errors: list[str] = []
    for sid in skip_ids:
        if sid not in SUPERSEDED:
            errors.append(f"{sid} is skipped but has no SUPERSEDED row")
            continue
        sup_id, narrowing = SUPERSEDED[sid]
        try:
            sub = _find(hooks, sid, "pre-commit")
            sup = _find(hooks, sup_id, "pre-push")
        except AssertionError as exc:
            errors.append(str(exc))
            continue
        sub_re, sup_re = re.compile(sub.get("files", "")), re.compile(sup.get("files", ""))
        lost = [f for f in files if sub_re.search(f) and not sup_re.search(f)]
        if lost:
            errors.append(f"{sup_id} misses files {sid} checks: {lost[:3]}")
        sub_t = set(sub.get("types_or", []) + sub.get("types", []))
        sup_t = set(sup.get("types_or", []) + sup.get("types", []))
        if sub_t and not sub_t <= sup_t:
            errors.append(f"{sup_id} types {sup_t} are not a superset of {sub_t}")
        narrowed = str(sub.get("entry", ""))
        for text in narrowing:
            narrowed = narrowed.replace(text, "'" if text.endswith("'") or "'" in text else "")
        sup_entry = str(sup.get("entry", "")).split()
        for token, cover_id in WIDENED.get(sup_id, {}).items():
            if token not in sup_entry:
                continue
            sup_entry.remove(token)
            try:
                cover = _find(hooks, cover_id, "pre-push")
            except AssertionError as exc:
                errors.append(f"{sup_id} {token}: {exc}")
                continue
            cover_re = re.compile(cover["files"])
            uncovered = [f for f in files if sub_re.search(f) and not cover_re.search(f)]
            if uncovered:
                errors.append(f"{sup_id} {token} but {cover_id} misses files: {uncovered[:3]}")
        if narrowed.split() != sup_entry:
            errors.append(f"{sid} and {sup_id} entries differ beyond {narrowing}")
        if sub.get("additional_dependencies") != sup.get("additional_dependencies"):
            errors.append(f"{sid} and {sup_id} differ in additional_dependencies")
    return errors


def _load() -> tuple[dict[str, Any], dict[str, Any]]:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return cfg, wf


def test_every_skipped_commit_hook_is_superseded_by_a_push_hook() -> None:
    cfg, wf = _load()
    skip_ids = wf["env"]["SUPERSEDED_COMMIT_HOOKS"].split(",")
    assert set(skip_ids) == set(SUPERSEDED)
    assert _check(cfg, skip_ids, _tracked()) == []


def test_skip_is_only_in_the_commit_stage_leg_and_push_leg_runs_on_same_events() -> None:
    _, wf = _load()
    job = wf["jobs"]["pre-commit-stage"]
    steps = {s["name"]: s for s in job["steps"] if "name" in s}
    commit = steps["Run pre-commit (pre-commit stage)"]
    push = steps["Run pre-commit (pre-push stage)"]
    assert "SUPERSEDED_COMMIT_HOOKS" in commit["env"]["SKIP"]
    assert "SUPERSEDED_COMMIT_HOOKS" not in push["env"]["SKIP"]
    assert "--hook-stage pre-push" in push["run"] and "--all-files" in push["run"]
    assert commit["if"] == "matrix.stage == 'pre-commit'"
    assert push["if"] == "matrix.stage == 'pre-push'"
    assert set(job["strategy"]["matrix"]["stage"]) >= {"pre-commit", "pre-push"}


def test_must_fire_when_superseding_hook_loses_coverage() -> None:
    cfg, _ = _load()
    for h in _hooks(cfg):
        if h["id"] == "frontend-build":
            h["files"] = r"^frontend/src/lib/"
    assert _check(cfg, ["frontend-check"], _tracked())


def test_must_fire_when_the_eslint_run_frontend_build_drops_is_not_covered() -> None:
    cfg, _ = _load()
    for h in _hooks(cfg):
        if h["id"] == "guard-eslint-ratchet":
            h["files"] = r"^frontend/scripts/"
    assert _check(cfg, ["frontend-check"], _tracked())


def test_frontend_build_skips_eslint_only_because_the_ratchet_runs_it() -> None:
    cfg, _ = _load()
    entry = _find(_hooks(cfg), "frontend-build", "pre-push")["entry"].split()
    assert "--no-eslint" in entry
    ratchet = _find(_hooks(cfg), "guard-eslint-ratchet", "pre-push")
    assert "check_eslint_ratchet.py" in ratchet["entry"]


def test_must_fire_on_skip_id_not_in_table() -> None:
    cfg, _ = _load()
    assert _check(cfg, ["ruff"], [])


def test_vacuous_commit_hooks_are_skipped_and_their_real_check_exists() -> None:
    cfg, wf = _load()
    assert set(wf["env"]["VACUOUS_COMMIT_HOOKS"].split(",")) == set(VACUOUS)
    steps = wf["jobs"]["pre-commit-stage"]["steps"]
    for hook, (kind, where) in VACUOUS.items():
        _find(_hooks(cfg), hook, "pre-commit")
        if kind == "hook":
            _find(_hooks(cfg), where, "pre-push")
        else:
            assert any(where in str(s.get("run", "")) for s in steps), (
                f"{hook}: no step runs {where}"
            )
    commit = next(s for s in steps if s.get("name") == "Run pre-commit (pre-commit stage)")
    push = next(s for s in steps if s.get("name") == "Run pre-commit (pre-push stage)")
    assert "VACUOUS_COMMIT_HOOKS" in commit["env"]["SKIP"]
    assert "VACUOUS_COMMIT_HOOKS" not in push["env"]["SKIP"]


def test_naming_leaks_runs_once_in_ci_through_seam_guard() -> None:
    cfg, wf = _load()
    assert set(wf["env"]["SEAM_GUARD_HOOKS"].split(",")) == set(SEAM_GUARD)
    steps = {s["name"]: s for s in wf["jobs"]["pre-commit-stage"]["steps"] if "name" in s}
    for leg in ("Run pre-commit (pre-commit stage)", "Run pre-commit (pre-push stage)"):
        assert "SEAM_GUARD_HOOKS" in steps[leg]["env"]["SKIP"]
    for hook, (tree, workflow) in SEAM_GUARD.items():
        tree_hook = _find(_hooks(cfg), tree, "pre-push")
        other = yaml.safe_load((REPO_ROOT / workflow).read_text(encoding="utf-8"))
        runs = [s.get("run", "") for job in other["jobs"].values() for s in job["steps"]]
        assert tree_hook["entry"] in runs, f"{workflow} no longer runs {tree_hook['entry']!r}"
        assert tree_hook.get("pass_filenames") is False
        assert hook == _find(_hooks(cfg), hook, "pre-commit")["id"]


def test_chart_gate_runs_once_in_ci_through_helm_workflow() -> None:
    """helm-static runs helm.yml's own script; helm-lint is one of the lints that script runs.

    helm.yml fires on every change under deploy/helm/ (the files both hooks check), so the two
    hooks are skipped in both legs here and the chart is linted once per PR, not twice.
    """
    cfg, wf = _load()
    assert set(wf["env"]["CHART_GATE_HOOKS"].split(",")) == {"helm-static", "helm-lint"}
    steps = {s["name"]: s for s in wf["jobs"]["pre-commit-stage"]["steps"] if "name" in s}
    for leg in LEGS:
        assert "CHART_GATE_HOOKS" in steps[leg]["env"]["SKIP"], leg
    hook = _find(_hooks(cfg), "helm-static", "pre-push")
    assert hook.get("pass_filenames") is False
    helm = yaml.safe_load((REPO_ROOT / ".github/workflows/helm.yml").read_text(encoding="utf-8"))
    runs = [s.get("run", "") for job in helm["jobs"].values() for s in job["steps"]]
    assert any(hook["entry"] in run for run in runs), (
        f"helm.yml no longer runs {hook['entry']!r}, so skipping helm-static in pre-commit.yml "
        "would leave the chart gate unrun in CI"
    )
    lint = _find(_hooks(cfg), "helm-lint", "pre-commit")
    static = (REPO_ROOT / hook["entry"]).read_text(encoding="utf-8")
    pins = (REPO_ROOT / "deploy/helm/tests/tool-versions.env").read_text(encoding="utf-8")
    assert "helm lint --strict" in lint["entry"] and "helm lint --strict" in static
    assert f'CT_IMAGE="{lint["entry"].split()[0]}"' in pins, "static.sh lints with another image"
    values = lint["entry"].split()[-1].removeprefix("deploy/helm/opentranscribe/")
    assert f'"$CHART_REL/{values}"' in static, "static.sh no longer lints helm-lint's values file"
    triggers = helm.get("on", helm.get(True))
    assert all("deploy/helm/**" in triggers[e]["paths"] for e in ("push", "pull_request"))


#: commit-stage hook -> the script its entry runs. Each already runs in the commit leg of this
#: workflow (``--all-files``, never skipped), so a workflow step running the script again is a
#: second run of the same check on the same tree (pipeline review row N6).
ONCE_THROUGH_HOOK = {
    "audit-tests": "scripts/guards/audit-tests.py",
    "audit-tests-selftest": "scripts/guards/audit-tests.py",
}


def _skip_lists(wf: dict[str, Any]) -> set[str]:
    return {i for v in wf["env"].values() for i in str(v).split(",")}


def _second_runs(cfg: dict[str, Any], wf: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for hook_id, script in ONCE_THROUGH_HOOK.items():
        if script not in _find(_hooks(cfg), hook_id, "pre-commit")["entry"]:
            errors.append(f"{hook_id} no longer runs {script}")
        if hook_id in _skip_lists(wf):
            errors.append(f"{hook_id} is skipped in CI, so the hook leg no longer runs it")
        errors += [
            f"job {name} step {s.get('name')!r} runs {script} again"
            for name, job in wf["jobs"].items()
            for s in job.get("steps", [])
            if script in str(s.get("run", ""))
        ]
    return errors


def test_the_test_auditor_runs_once_through_its_hooks() -> None:
    cfg, wf = _load()
    assert _second_runs(cfg, wf) == []


def test_must_fire_when_a_step_reruns_the_auditor() -> None:
    cfg, wf = _load()
    wf["jobs"]["changes"]["steps"].append(
        {"name": "x", "run": "python3 scripts/guards/audit-tests.py"}
    )
    assert _second_runs(cfg, wf)


#: env list of path-gated hooks -> the ``changes`` job output that un-skips them. Both legs skip
#: the list unless the PR touches one of the output's paths (or the run is manual), the way
#: FRONTEND_ONLY_HOOKS always was (pipeline review rows N7 and N8).
PATH_GATED: dict[str, str] = {
    "FRONTEND_ONLY_HOOKS": "frontend",
    "RUST_HOOKS": "rust",
    "DOCS_HOOKS": "docs",
}
#: hooks that need the Rust toolchain in this workflow (the engine gates run in engine.yml).
RUST_ENTRY_MARKERS = ("engine-spikes", "check_unused_pub.py")
LEGS = ("Run pre-commit (pre-commit stage)", "Run pre-commit (pre-push stage)")


def _glob_re(glob: str) -> re.Pattern[str]:
    out = re.escape(glob).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace("\0", ".*")
    return re.compile(f"^{out}$")


def _filters(wf: dict[str, Any]) -> dict[str, list[str]]:
    step = next(s for s in wf["jobs"]["changes"]["steps"] if s.get("id") == "filter")
    loaded: dict[str, list[str]] = yaml.safe_load(step["with"]["filters"])
    return loaded


def _gate_errors(cfg: dict[str, Any], wf: dict[str, Any], files: list[str]) -> list[str]:
    errors: list[str] = []
    hooks = _hooks(cfg)
    skipped_engine = set(wf["env"]["ENGINE_GATE_HOOKS"].split(","))
    rust = {
        h["id"]
        for h in hooks
        if any(m in str(h.get("entry", "")) for m in RUST_ENTRY_MARKERS)
        and h["id"] not in skipped_engine
    }
    if set(wf["env"].get("RUST_HOOKS", "").split(",")) != rust:
        errors.append(f"RUST_HOOKS must list exactly the toolchain hooks {sorted(rust)}")
    filters = _filters(wf)
    outputs = wf["jobs"]["changes"]["outputs"]
    steps = {s["name"]: s for s in wf["jobs"]["pre-commit-stage"]["steps"] if "name" in s}
    for env_name, output in PATH_GATED.items():
        if output not in outputs or output not in filters:
            errors.append(f"changes job has no {output} filter and output")
            continue
        globs = [_glob_re(g) for g in filters[output]]
        for leg in LEGS:
            skip = steps[leg]["env"]["SKIP"]
            if f"needs.changes.outputs.{output} != 'true'" not in skip or env_name not in skip:
                errors.append(f"{leg} does not skip {env_name} on needs.changes.outputs.{output}")
        for hook_id in wf["env"].get(env_name, "").split(","):
            for h in [h for h in hooks if h["id"] == hook_id]:
                hook_re = re.compile(h.get("files", ""))
                lost = [
                    f for f in files if hook_re.search(f) and not any(g.match(f) for g in globs)
                ]
                if lost:
                    errors.append(f"{hook_id} checks {lost[:2]}, which the {output} filter misses")
    return errors


def test_path_gated_hooks_run_on_every_file_they_check() -> None:
    cfg, wf = _load()
    assert _gate_errors(cfg, wf, _tracked()) == []


def test_must_fire_when_a_gate_filter_misses_a_hooks_files() -> None:
    cfg, wf = _load()
    step = next(s for s in wf["jobs"]["changes"]["steps"] if s.get("id") == "filter")
    narrowed = _filters(wf)
    narrowed["rust"] = ["engine/**"]
    step["with"]["filters"] = yaml.safe_dump(narrowed)
    assert any("rust filter misses" in e for e in _gate_errors(cfg, wf, _tracked()))


def test_toolchain_and_cargo_cache_steps_run_only_for_rust_changes() -> None:
    _, wf = _load()
    steps = {s["name"]: s for s in wf["jobs"]["pre-commit-stage"]["steps"] if "name" in s}
    for name in (
        "Install the spike workspace's Rust toolchain",
        "Install cargo-deny and cargo-shear",
        "Cache cargo registry and the hook build output",
    ):
        assert "needs.changes.outputs.rust == 'true'" in steps[name].get("if", ""), name
    paths = steps["Cache cargo registry and the hook build output"]["with"]["path"]
    assert "~/.cargo/registry/cache" in paths and ".claude/tmp/cargo-target" in paths


def test_docs_hooks_are_exactly_the_ones_that_install_docs_site() -> None:
    cfg, wf = _load()
    installs = {
        h["id"]
        for h in _hooks(cfg)
        if "docs-build.sh" in str(h.get("entry", ""))
        or "cd docs-site && npm ci" in str(h.get("entry", ""))
    }
    assert set(wf["env"]["DOCS_HOOKS"].split(",")) == installs


def test_docs_site_lock_keys_the_npm_cache_when_the_docs_hooks_run() -> None:
    _, wf = _load()
    node = next(
        s for s in wf["jobs"]["pre-commit-stage"]["steps"] if s.get("name") == "Set up Node.js"
    )
    path = node["with"]["cache-dependency-path"]
    assert "needs.changes.outputs.docs == 'true'" in path and "*/package-lock.json" in path
