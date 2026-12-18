"""Tests for ``scripts/guards/check_yaml_lint.py`` (the yamllint ratchet)."""

from __future__ import annotations

from _guard_harness import RatchetSuite
from _guard_harness import load_guard

guard = load_guard("check_yaml_lint.py")

A = 'ci/a.yml:1:1: [warning] missing document start "---" (document-start)'
B = "ci/a.yml:4:3: [error] too many spaces after colon (colons)"


class TestYamlLint(RatchetSuite):
    guard = guard
    tool = "yamllint"
    version_flag = "--version"
    version_line = "yamllint {version}"
    reason = "the yamllint ratchet written before it was linted"
    files = {"ci/a.yml": "x\n", "scripts/guards/config/yamllint.yaml": "\n"}
    first_key = "ci/a.yml::document-start"
    FIRST = A
    SECOND = B

    def render(self, findings):
        return "\n".join(findings)

    def test_parse_counts_findings_per_file_and_rule(self) -> None:
        assert guard.parse(self.render([A, A, B])) == {
            "ci/a.yml::document-start": 2,
            "ci/a.yml::colons": 1,
        }


def test_helm_templates_are_not_linted_but_other_yaml_is(tmp_path, monkeypatch) -> None:
    """Go templates are not YAML (yamllint reads `{{` as a syntax error); other YAML is linted."""
    import subprocess

    root = tmp_path / "repo"
    planted = {
        "ci/a.yml": "x: 1\n",
        "deploy/helm/chart/templates/dep.yaml": "a: {{ .Values.x }}\n",
        "deploy/helm/chart/values.yaml": "x: 1\n",
        "scripts/guards/config/yamllint.yaml": "\n",
    }
    for name, content in planted.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    seen = tmp_path / "argv.txt"
    tool = bindir / "yamllint"
    tool.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "yamllint {guard.PINNED}"; exit 0; fi\n'
        f'printf "%s\\n" "$@" > "{seen}"\n',
        encoding="utf-8",
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")

    assert guard.scan(root) == {}

    argv = seen.read_text(encoding="utf-8").split()
    assert "ci/a.yml" in argv
    assert "deploy/helm/chart/values.yaml" in argv
    assert "deploy/helm/chart/templates/dep.yaml" not in argv
