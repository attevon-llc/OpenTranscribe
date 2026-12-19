"""Tests for the duplicate-code ratchet in ``scripts/guards/check_duplicates.py``."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_duplicates.py"
REASON = "pre-existing duplicated blocks, merged in the duplicate-code lanes"


def _load():
    spec = importlib.util.spec_from_file_location("_guard_duplicates_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def _side(name: str) -> dict:
    return {"name": f"/r/{name}", "start": 1, "end": 9}


def clone(a: str, b: str, tokens: int = 120) -> dict:
    return {
        "firstFile": _side(a),
        "secondFile": _side(b),
        "tokens": tokens,
        "lines": 9,
        "format": "python",
    }


def report(*clones: dict) -> str:
    return json.dumps({"duplicates": list(clones), "statistics": {}})


def run(tmp_path: Path, text: str, baseline: str, *extra: str) -> int:
    rep = tmp_path / "report.json"
    rep.write_text(text, encoding="utf-8")
    base = tmp_path / "baseline.txt"
    base.write_text(baseline, encoding="utf-8")
    argv = ["--root", "/r", "--jscpd-json", str(rep), "--baseline", str(base), *extra]
    return int(guard.main(argv))


def test_parse_counts_each_side_and_sorts_largest_first() -> None:
    counts, clones = guard.parse(
        report(clone("a.py", "b.py", 100), clone("a.py", "frontend/src/c.ts", 300)), Path("/r")
    )
    assert counts == {"a.py": 2, "b.py": 1, "frontend/src/c.ts": 1}
    assert [c["tokens"] for c in clones] == [300, 100]
    assert clones[0]["area"] == "backend+frontend"


def test_parse_fails_closed_on_malformed_report() -> None:
    with pytest.raises(guard.bl.ScanError):
        guard.parse("{}", Path("/r"))
    with pytest.raises(guard.bl.ScanError):
        guard.parse(report({"firstFile": {}}), Path("/r"))


def test_new_clone_fails_and_baselined_passes(tmp_path: Path) -> None:
    text = report(clone("a.py", "b.py"))
    assert run(tmp_path, text, "") == 1
    assert run(tmp_path, text, f"a.py\t1\t{REASON}\nb.py\t1\t{REASON}\n") == 0


def test_second_clone_in_baselined_file_fails(tmp_path: Path) -> None:
    text = report(clone("a.py", "b.py"), clone("a.py", "c.py"))
    base = f"a.py\t1\t{REASON}\nb.py\t1\t{REASON}\nc.py\t1\t{REASON}\n"
    assert run(tmp_path, text, base) == 1


def test_tighten_and_report(tmp_path: Path) -> None:
    out = tmp_path / "groups.json"
    assert run(tmp_path, report(), f"a.py\t1\t{REASON}\n", "--tighten", "--report", str(out)) == 0
    assert (tmp_path / "baseline.txt").read_text(encoding="utf-8") == ""
    assert json.loads(out.read_text(encoding="utf-8"))["clones"] == []


def test_empty_reports_the_baselined_clone_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = report(clone("a.py", "b.py"))
    base = f"a.py\t1\t{REASON}\nb.py\t1\t{REASON}\n"
    assert run(tmp_path, text, base) == 0
    capsys.readouterr()
    assert run(tmp_path, text, base, "--empty") == 1
    captured = capsys.readouterr()
    assert "a.py: 1 clone fragment(s) (new violation" in captured.out + captured.err
    assert (tmp_path / "baseline.txt").read_text(encoding="utf-8") == base


# --- the per-language scans -------------------------------------------------------------------

_JSCPD = _REPO / "frontend" / "node_modules" / ".bin" / "jscpd"

# Two planted files per scan: the same 40-line body twice is a clone far over 100 tokens.
_PLANTED = {
    "rust": ("engine/crates/x/src/{n}.rs", "fn f{i}() {{ let a{i} = g(b{i}, c{i}); }}\n"),
    "shell": ("scripts/{n}.sh", 'echo "value ${{V{i}}}"; x{i}=$(cmd{i} --flag "$a{i}")\n'),
    "yaml": ("{n}.yml", "svc{i}:\n  image: img{i}\n  restart: always{i}\n  command: run{i} --x\n"),
    "sql": ("{n}.sql", "SELECT a{i}, b{i} FROM t{i} WHERE c{i} = {i} AND d{i} > {i};\n"),
    "docker": (
        "{n}/Dockerfile.prod",
        "RUN apt-get install -y pkg{i} && echo step{i} > /tmp/f{i}\n",
    ),
    "markdown": ("docs-site/docs/{n}.md", "echo value{i} && run{i} --flag x{i}\n"),
}


def _plant(root: Path, name: str) -> None:
    template, line = _PLANTED[name]
    body = "".join(line.format(i=i) for i in range(40))
    if name == "markdown":
        body = f"```bash\n{body}```\n"
    for n in ("one", "two"):
        path = root / template.format(n=n)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _root_with_jscpd(tmp_path: Path) -> Path:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "node_modules").symlink_to(_JSCPD.parents[1])
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_every_covered_format_is_a_scan() -> None:
    names = {s.name for s in guard.SCANS}
    assert names == {"source", "rust", "shell", "yaml", "sql", "docker", "markdown"}
    assert {s.formats for s in guard.SCANS if s.name != "source"} == {
        "rust",
        "bash",
        "yaml",
        "sql",
        "docker",
        "markdown",
    }


@pytest.mark.host_venv_only
@pytest.mark.parametrize("name", ["rust", "shell", "yaml", "sql", "docker", "markdown"])
def test_planted_clone_in_each_new_language_is_found(tmp_path: Path, name: str) -> None:
    root = _root_with_jscpd(tmp_path)
    scan = next(s for s in guard.SCANS if s.name == name)
    _plant(root, name)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    counts, clones = guard.parse(guard._run_scan(root, scan, 120), root)
    assert clones, f"no clone found in the planted {name} files"
    assert len(counts) == 2 and all(n == 1 for n in counts.values())


def test_a_scan_with_nothing_to_read_fails_closed(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for scan in guard.SCANS:
        with pytest.raises(guard.bl.ScanError, match="found nothing to read"):
            guard._targets(tmp_path, scan)


def test_docker_scan_reads_dockerfile_variants_but_not_dockerignore(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name in ("Dockerfile", "Dockerfile.prod", "Dockerfile.dockerignore", "x/Dockerfile.lite"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("FROM scratch\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    scan = next(s for s in guard.SCANS if s.name == "docker")
    assert sorted(guard._targets(tmp_path, scan)) == [
        "Dockerfile",
        "Dockerfile.prod",
        "x/Dockerfile.lite",
    ]


def test_allowlisted_clone_passes_and_is_not_also_baselined(tmp_path: Path) -> None:
    (tmp_path / "allowlists").mkdir()
    (tmp_path / "baselines").mkdir()
    (tmp_path / "allowlists" / "duplicates.txt").write_text(
        "a.py\t1\tsingle-file-installer: standalone copy that must run with no siblings\n"
    )
    rep = tmp_path / "report.json"
    rep.write_text(report(clone("a.py", "b.py")), encoding="utf-8")
    base = tmp_path / "baselines" / "duplicates.txt"
    base.write_text(f"b.py\t1\t{REASON}\n", encoding="utf-8")
    argv = ["--root", "/r", "--jscpd-json", str(rep), "--baseline", str(base)]
    assert guard.main(argv) == 0
    base.write_text(f"a.py\t1\t{REASON}\nb.py\t1\t{REASON}\n", encoding="utf-8")
    assert guard.main(argv) == 1
