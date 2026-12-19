"""``scripts/pipeline/cache.py``: the content key and the PASS-only result store.

Each test drives the real module against a throwaway git repository. The plan's proofs that
reuse cannot produce a stale pass (fast-pipeline plan section 4.3) are here: 2 (a non-PASS is
never cached), 3 (a dirty tree yields no key and no record) and 5 (a runner change invalidates
every key), plus the tree-moved-under-the-leg refusal and the tripwire.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[4]
CACHE_PY = REPO / "scripts" / "pipeline" / "cache.py"


def _load() -> ModuleType:
    """Load cache.py from its path: it is a standalone script, not an importable package."""
    spec = importlib.util.spec_from_file_location("pipeline_cache", CACHE_PY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["pipeline_cache"] = module
    spec.loader.exec_module(module)
    return module


cache = _load()


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


def commit(root: Path, files: dict[str, str], message: str = "c") -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    commit(
        root,
        {
            ".gitignore": ".test-matrix/\n",
            ".pre-commit-config.yaml": "repos: []\n",
            "scripts/pipeline/runner.py": "RUNNER = 1\n",
            "scripts/test/leg.sh": "#!/bin/bash\nexit 0\n",
            "engine/src/lib.rs": "fn a() {}\n",
            "engine/Cargo.lock": "lock\n",
            "docs/readme.md": "docs\n",
        },
    )
    return root


def key_of(repo: Path, **kw: object) -> str:
    kw.setdefault("environ", {})
    return str(cache.compute_key(repo, "1.2", "scripts/test/leg.sh --x", **kw).key)


def pass_record(key: str, **extra: object) -> dict[str, object]:
    return {"leg": "1.2", "key": key, "verdict": "PASS", "run_dir": "/nonexistent", **extra}


# ── the key ──────────────────────────────────────────────────────────────────────────────────


def test_the_key_follows_the_tree_not_the_commit(repo: Path) -> None:
    first = key_of(repo)
    git(repo, "commit", "-q", "--amend", "-m", "another message")
    assert key_of(repo) == first, "an amended message with the same content must keep the key"
    commit(repo, {"docs/readme.md": "changed\n"})
    assert key_of(repo) != first, "a content change must change the key"


def test_the_leg_command_and_extra_inputs_enter_the_key(repo: Path) -> None:
    base = key_of(repo)
    assert cache.compute_key(repo, "1.8", "scripts/test/leg.sh --x", environ={}).key != base
    assert cache.compute_key(repo, "1.2", "scripts/test/leg.sh --y", environ={}).key != base
    assert key_of(repo, extra="img\tsha256:aa") != key_of(repo, extra="img\tsha256:bb")


def test_the_declared_environment_enters_the_key_and_nothing_else(repo: Path) -> None:
    base = key_of(repo, environ={"HOME": "/a", "TERM": "x"})
    assert key_of(repo, environ={"HOME": "/b", "TERM": "y", "FOO": "1"}) == base
    for name in ("SKIP", "OT_TEST_SHARDS", "RELEASE_HOST_ARCH_ONLY", "PRE_COMMIT_HOME"):
        assert key_of(repo, environ={name: "1"}) != base, f"{name} must enter the key"


def test_a_runner_change_invalidates_every_key(repo: Path) -> None:
    """Proof 5: flip one byte of the pipeline runner; the runner hash itself must move.

    The tree moves too, so the runner hash is checked on its own: it is what still covers the
    runner for a key whose inputs (an L2 leg's globs) would not.
    """
    before = cache.compute_key(repo, "1.2", "scripts/test/leg.sh --x", environ={})
    runner = repo / "scripts" / "pipeline" / "runner.py"
    data = bytearray(runner.read_bytes())
    data[0] ^= 1
    runner.write_bytes(bytes(data))
    git(repo, "commit", "-qam", "runner")
    after = cache.compute_key(repo, "1.2", "scripts/test/leg.sh --x", environ={})
    assert after.key != before.key
    assert after.parts["runner"] != before.parts["runner"]
    # The leg's own entry script is part of the runner hash as well.
    alone = cache.compute_key(repo, "1.2", "x", entries=[], environ={}).parts["runner"]
    with_entry = cache.compute_key(repo, "1.2", "x", entries=["scripts/test/leg.sh"], environ={})
    assert alone != with_entry.parts["runner"]


def test_entry_scripts_are_the_repository_files_a_command_names(repo: Path) -> None:
    log = repo.parent / "runs.log"
    log.write_text("grows on every run\n")
    (repo / ".test-matrix").mkdir()
    (repo / ".test-matrix" / "out.log").write_text("ignored\n")
    cmd = (
        'SKIP=$X ./scripts/test/leg.sh run && scripts/missing.sh; echo "scripts/test/leg.sh"'
        f" >> {log}; cat .test-matrix/out.log {repo}/docs/readme.md"
    )
    assert cache.entry_scripts(cmd, repo) == ["scripts/test/leg.sh"]


@pytest.mark.parametrize("change", ["modified", "untracked", "staged"])
def test_a_dirty_tree_yields_no_key(repo: Path, change: str) -> None:
    """Proof 3."""
    if change == "modified":
        (repo / "docs" / "readme.md").write_text("dirty\n", encoding="utf-8")
    elif change == "untracked":
        (repo / "stray.py").write_text("x = 1\n", encoding="utf-8")
    else:
        (repo / "docs" / "readme.md").write_text("staged\n", encoding="utf-8")
        git(repo, "add", "docs/readme.md")
    with pytest.raises(cache.DirtyTreeError):
        key_of(repo)
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CACHE_PY),
            "--repo",
            str(repo),
            "key",
            "--leg",
            "1",
            "--command",
            "x",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={"OT_RESULT_CACHE_DIR": str(repo.parent / "s"), "PATH": "/usr/bin:/bin"},
    )
    assert done.returncode == 3 and not done.stdout, done.stderr


def test_an_ignored_file_does_not_make_the_tree_dirty(repo: Path) -> None:
    (repo / ".test-matrix").mkdir()
    (repo / ".test-matrix" / "x").write_text("run output\n", encoding="utf-8")
    assert key_of(repo)


# ── the store ────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "verdict", ["FAIL", "SKIP", "BLOCKED", "ABORT", "HARNESS FAILED", "pass", ""]
)
def test_a_non_pass_is_never_cached(repo: Path, tmp_path: Path, verdict: str) -> None:
    """Proof 2: SKIP/NOT MEASURED and every other non-PASS writes nothing."""
    store = cache.Store(tmp_path / "store")
    k = cache.compute_key(repo, "2b", "x", environ={})
    assert store.record({**pass_record(k.key), "verdict": verdict}) is None
    assert (
        cache.record_pass(
            repo, store, key=k.key, tree=k.tree, leg="2b", verdict=verdict, run_dir="/r"
        )
        is None
    )
    assert not store.root.exists() or not list(store.root.rglob("*.json"))
    assert store.lookup(k.key) is None


def test_a_pass_is_recorded_atomically_and_found(repo: Path, tmp_path: Path) -> None:
    store = cache.Store(tmp_path / "store")
    k = cache.compute_key(repo, "1.2", "x", environ={})
    path = cache.record_pass(
        repo, store, key=k.key, tree=k.tree, leg="1.2", verdict="PASS", run_dir="/r/1", wall_s=7
    )
    assert path == store.path(k.key)
    rec = store.lookup(k.key)
    assert rec and rec["verdict"] == "PASS" and rec["tree"] == k.tree and rec["run_dir"] == "/r/1"
    assert rec["commit"] == git(repo, "rev-parse", "HEAD")
    assert not list(store.root.rglob(".tmp-*")), "the temporary file must be renamed, not left"


def test_a_planted_record_that_is_not_a_pass_of_its_key_is_ignored(tmp_path: Path) -> None:
    store = cache.Store(tmp_path / "store")
    key = "ab" * 32
    store.path(key).parent.mkdir(parents=True)
    for rec in (
        {"key": key, "verdict": "SKIP", "schema": "v1"},
        {"key": "cd" * 32, "verdict": "PASS", "schema": "v1"},
        {"key": key, "verdict": "PASS", "schema": "v0"},
    ):
        store.path(key).write_text(json.dumps(rec), encoding="utf-8")
        assert store.lookup(key) is None, rec
    store.path(key).write_text("{not json", encoding="utf-8")
    assert store.lookup(key) is None


def test_a_pass_on_a_tree_that_moved_under_the_leg_is_not_recorded(
    repo: Path, tmp_path: Path
) -> None:
    store = cache.Store(tmp_path / "store")
    k = cache.compute_key(repo, "1.1", "x", environ={})
    (repo / "docs" / "readme.md").write_text("an auto-fixer rewrote me\n", encoding="utf-8")
    with pytest.raises(cache.DirtyTreeError):
        cache.record_pass(
            repo, store, key=k.key, tree=k.tree, leg="1.1", verdict="PASS", run_dir="/r"
        )
    git(repo, "commit", "-qam", "moved")
    with pytest.raises(cache.DirtyTreeError, match="tree changed"):
        cache.record_pass(
            repo, store, key=k.key, tree=k.tree, leg="1.1", verdict="PASS", run_dir="/r"
        )
    assert store.lookup(k.key) is None


def test_the_tripwire_fires_when_a_full_run_contradicts_a_stored_pass(tmp_path: Path) -> None:
    store = cache.Store(tmp_path / "store")
    key = "ef" * 32
    assert cache.tripwire(store, key, "FAIL") is None, "no stored PASS: nothing to contradict"
    store.record(pass_record(key, run_dir="/runs/a"))
    assert cache.tripwire(store, key, "PASS") is None
    alarm = cache.tripwire(store, key, "FAIL")
    assert alarm and "TRIPWIRE" in alarm and "/runs/a" in alarm


def test_prune_removes_only_old_records_whose_run_is_gone(tmp_path: Path) -> None:
    store = cache.Store(tmp_path / "store")
    now = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)
    old = (now - dt.timedelta(days=31)).isoformat()
    kept_run = tmp_path / "run-still-here"
    kept_run.mkdir()
    rows = {
        "a" * 64: {"utc": old, "run_dir": str(tmp_path / "gone")},
        "b" * 64: {"utc": old, "run_dir": str(kept_run)},
        "c" * 64: {"utc": (now - dt.timedelta(days=2)).isoformat(), "run_dir": "/gone"},
    }
    for key, extra in rows.items():
        store.record(pass_record(key, **extra))
    assert store.expire(30, apply=False, now=now) == [store.path("a" * 64)]
    assert store.path("a" * 64).exists(), "a dry run removes nothing"
    store.expire(30, apply=True, now=now)
    assert [p.exists() for p in map(store.path, rows)] == [False, True, True]


# ── L2 inputs and the closure proof ──────────────────────────────────────────────────────────


def test_l2_keys_follow_only_the_globs_and_the_global_inputs(repo: Path) -> None:
    def l2() -> str:
        return key_of(repo, level="L2", globs=["engine/**"])

    base = l2()
    commit(repo, {"docs/readme.md": "outside the globs\n"})
    assert l2() == base, "a change outside the globs keeps an L2 key"
    commit(repo, {"engine/src/lib.rs": "fn b() {}\n"})
    after_engine = l2()
    assert after_engine != base
    commit(repo, {".pre-commit-config.yaml": "repos: [x]\n"})
    assert l2() != after_engine, "a global input change moves every L2 key"


def test_an_l2_glob_that_matches_nothing_is_refused(repo: Path) -> None:
    with pytest.raises(ValueError, match="matches no tracked file"):
        key_of(repo, level="L2", globs=["engnie/**"])
    with pytest.raises(ValueError, match="needs its input globs"):
        key_of(repo, level="L2")


def _dep_info(target: Path, paths: Sequence[Path]) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    escaped = " ".join(str(p).replace(" ", "\\ ") for p in paths)
    dep = target / "debug" / "deps" / "lib.d"
    dep.parent.mkdir(parents=True, exist_ok=True)
    dep.write_text(
        f"{target}/debug/deps/liba.rlib: {escaped}\n\n" + "".join(f"{p}:\n" for p in paths),
        encoding="utf-8",
    )
    return dep


def test_parse_dep_info_reads_targets_prerequisites_and_escaped_spaces() -> None:
    text = "/t/out: /r/a.rs /r/with\\ space.rs \\\n /r/b.rs\n\n/r/a.rs:\n"
    assert cache.parse_dep_info(text) == {"/t/out", "/r/a.rs", "/r/with space.rs", "/r/b.rs"}


def _closure(
    repo: Path, store_dir: Path, target: Path, *globs: str
) -> subprocess.CompletedProcess[str]:
    args = [a for g in globs for a in ("--glob", g)]
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(CACHE_PY),
            "--repo",
            str(repo),
            "closure",
            "--leg",
            "1.1e",
            "--dep-info-dir",
            str(target),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={"OT_RESULT_CACHE_DIR": str(store_dir), "PATH": "/usr/bin:/bin"},
    )


def test_the_closure_proof_demotes_a_leg_that_reads_outside_its_globs(
    repo: Path, tmp_path: Path
) -> None:
    """Proof 1 (unit level): a planted include_str! of docs/readme.md is outside engine/**."""
    store_dir = tmp_path / "store"
    target = repo / ".test-matrix" / "target"
    _dep_info(target, [repo / "engine" / "src" / "lib.rs", repo / "engine" / "Cargo.lock"])
    ok = _closure(repo, store_dir, target, "engine/**")
    assert ok.returncode == 0, ok.stderr
    assert not cache.Store(store_dir).l2_demoted("1.1e")

    _dep_info(target, [repo / "engine" / "src" / "lib.rs", repo / "docs" / "readme.md"])
    bad = _closure(repo, store_dir, target, "engine/**")
    assert bad.returncode == 1 and "docs/readme.md" in bad.stderr
    store = cache.Store(store_dir)
    assert store.l2_demoted("1.1e")
    demoted = cache.compute_key(
        repo, "1.1e", "x", level="L2", globs=["engine/**"], store=store, environ={}
    )
    assert demoted.level == "L1" and demoted.parts["inputs"].startswith("L1 ")


def test_the_closure_ignores_untracked_build_output_and_refuses_an_empty_target(
    repo: Path, tmp_path: Path
) -> None:
    target = repo / ".test-matrix" / "target"
    _dep_info(target, [repo / "engine" / "src" / "lib.rs", target / "debug" / "build" / "out.rs"])
    assert _closure(repo, tmp_path / "s", target, "engine/**").returncode == 0
    empty = repo / ".test-matrix" / "empty"
    empty.mkdir()
    assert _closure(repo, tmp_path / "s", empty, "engine/**").returncode == 2


# ── the environment fingerprint and the S inputs ─────────────────────────────────────────────


def test_env_classes_ask_the_tools_the_plan_names(repo: Path) -> None:
    calls: list[list[str]] = []

    def fake(argv: Sequence[str], cwd: Path) -> str:
        calls.append(list(argv))
        return "v1"

    text = cache.env_fingerprint(["stack", "rust", "node", "python", "scan"], repo, fake)
    flat = [" ".join(c) for c in calls]
    for wanted in (
        "-VV",
        "pip freeze --all",
        "node -v",
        "rustc -Vv",
        "cargo nextest --version",
        "docker compose version --short",
        "nvidia-smi",
        "trivy --version",
    ):
        assert any(wanted in c for c in flat), wanted
    assert "[scan]" in text and "day " in text
    with pytest.raises(ValueError):
        cache.env_fingerprint(["gpu"], repo, fake)


def test_a_tool_version_change_moves_the_key(repo: Path) -> None:
    def fp(version: str) -> str:
        return str(
            cache.compute_key(
                repo, "1.1e", "x", env_classes=["rust"], environ={}, run=lambda a, c: version
            ).key
        )

    assert fp("rustc 1.90") != fp("rustc 1.91")


def test_images_of_reads_the_tag_and_id_columns(tmp_path: Path) -> None:
    legs = tmp_path / "legs.tsv"
    legs.write_text(
        "b\tr/b\tlinux/amd64\tr/b:v1\tsha256:2\na\tr/a\tlinux/amd64\tr/a:v1\tsha256:1\n"
    )
    assert cache.images_of(legs) == "r/a:v1\tsha256:1\nr/b:v1\tsha256:2"
    legs.write_text("")
    with pytest.raises(ValueError):
        cache.images_of(legs)


def test_the_cli_round_trip_key_record_lookup(repo: Path, tmp_path: Path) -> None:
    env = {"OT_RESULT_CACHE_DIR": str(tmp_path / "s"), "PATH": "/usr/bin:/bin"}

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(CACHE_PY), "--repo", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

    key, tree = cli("key", "--leg", "1.8", "--command", "scripts/test/leg.sh").stdout.split()
    assert cli("lookup", key).returncode == 1
    skip = cli(
        "record",
        "--key",
        key,
        "--tree",
        tree,
        "--leg",
        "1.8",
        "--verdict",
        "SKIP",
        "--run-dir",
        "/r",
    )
    assert skip.returncode == 0 and "never cached" in skip.stdout
    assert cli("lookup", key).returncode == 1
    assert (
        cli(
            "record",
            "--key",
            key,
            "--tree",
            tree,
            "--leg",
            "1.8",
            "--verdict",
            "PASS",
            "--run-dir",
            "/r",
        ).returncode
        == 0
    )
    found = cli("lookup", key)
    assert found.returncode == 0 and json.loads(found.stdout)["run_dir"] == "/r"
    assert cli("lookup", key, "--field", "run_dir").stdout.strip() == "/r"
    assert cli("tripwire", "--key", key, "--verdict", "FAIL").returncode == 1
