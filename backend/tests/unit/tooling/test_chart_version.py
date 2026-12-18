"""The Helm chart's ``appVersion`` must equal ``VERSION`` (plan 14, K8S-2).

``check-version-consistency.py`` is the one implementation; ``20-bump.sh`` writes the
chart in the same step as the other version sources. This test runs the
``chart-app-version`` check against fixture trees, so a stale chart fails without Helm.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
CHECKER = REPO_ROOT / "scripts" / "release" / "check-version-consistency.py"
CHART = Path("deploy") / "helm" / "opentranscribe" / "Chart.yaml"


def _checker():
    spec = importlib.util.spec_from_file_location("check_version_consistency", CHECKER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass resolves annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _result(monkeypatch, tmp_path: Path, version: str, chart_text: str | None):
    checker = _checker()
    (tmp_path / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    if chart_text is not None:
        (tmp_path / CHART).parent.mkdir(parents=True)
        (tmp_path / CHART).write_text(chart_text, encoding="utf-8")
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)
    ctx = checker.Ctx(mode="ci", version_file=version, semver=version[1:])
    checker.check_chart_app_version(ctx)
    (result,) = [r for r in ctx.results if r.check_id == "chart-app-version"]
    return result


def _chart(app_version: str) -> str:
    return f'apiVersion: v2\nname: opentranscribe\nversion: 0.1.0\nappVersion: "{app_version}"\n'


def test_matching_app_version_passes(monkeypatch, tmp_path):
    assert _result(monkeypatch, tmp_path, "v1.2.3", _chart("v1.2.3")).status == "pass"


def test_differing_app_version_fails(monkeypatch, tmp_path):
    result = _result(monkeypatch, tmp_path, "v1.2.3", _chart("v1.2.2"))
    assert result.status == "fail"
    assert "v1.2.2" in result.detail and "v1.2.3" in result.detail


def test_unquoted_app_version_is_read(monkeypatch, tmp_path):
    text = "apiVersion: v2\nappVersion: v1.2.3 # the release\n"
    assert _result(monkeypatch, tmp_path, "v1.2.3", text).status == "pass"


def test_missing_app_version_fails(monkeypatch, tmp_path):
    assert _result(monkeypatch, tmp_path, "v1.2.3", "apiVersion: v2\n").status == "fail"


def test_missing_chart_is_skipped(monkeypatch, tmp_path):
    assert _result(monkeypatch, tmp_path, "v1.2.3", None).status == "skip"


def test_check_runs_in_ci_mode():
    checker = _checker()
    assert checker.check_chart_app_version in checker.CHECKS["ci"]


def test_committed_chart_matches_version():
    assert (REPO_ROOT / CHART).is_file()
    checker = _checker()
    ctx = checker.Ctx(mode="ci")
    checker.check_version_file(ctx)
    checker.check_chart_app_version(ctx)
    assert [r.status for r in ctx.results if r.check_id == "chart-app-version"] == ["pass"]
