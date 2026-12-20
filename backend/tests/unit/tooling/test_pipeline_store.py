"""scripts/pipeline/store.py and its wiring in ``ot-pipeline``: reuse, PASS-only records, tripwire.

Each test drives the real scheduler (or the real ``cli._run``) on a planted leg table against a
throwaway git repository, with the result store in a scratch folder.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

cache = load("cache")
cli = load("cli")
model = load("model")
scheduler = load("scheduler")
store_mod = load("store")
V = model.Verdict


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "leg.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    # As in the real repo: the pipeline's own records (durations.json) must not dirty the tree.
    (root / ".gitignore").write_text(".test-matrix/\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c")
    monkeypatch.setenv(cache.CACHE_ENV, str(tmp_path / "results"))
    return root


def _leg(leg_id: str, command: str, modes: str = '["prep"]') -> str:
    return (
        f"\n[[leg]]\nid = \"{leg_id}\"\ncommand = '{command}'\nmodes = {modes}\n"
        "expected_s = 1\ntimeout_s = 30\n"
    )


def _store(repo: Path, out: Path, *, reuse: bool = True) -> Any:
    return store_mod.CacheStore(
        repo,
        cache.Store(cache.default_store_root(repo)),
        mode="prep",
        run_dir=out,
        version="0.0.0",
        reuse=reuse,
    )


def _schedule(tmp_path: Path, repo: Path, legs: str, out: Path) -> dict[str, Any]:
    table = model.load(write_table(tmp_path / "legs.toml", legs))
    ctx = scheduler.RunContext(
        out=out,
        values={"version": "0.0.0", "head": "h"},
        env=dict(os.environ),
        commit="h",
        clean=True,
        gate_poll_s=0.05,
    )
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    sched = scheduler.Scheduler(table, list(table.legs), pool, ctx, store=_store(repo, out))
    return {r.leg: r for r in asyncio.run(sched.run())}


def _records(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "results").glob("??/*.json"))


def test_a_skipped_leg_has_a_key_but_writes_no_record(tmp_path: Path, repo: Path) -> None:
    got = _schedule(tmp_path, repo, _leg("skip", "exit 5"), tmp_path / "run1")
    assert got["skip"].verdict == V.SKIP
    assert got["skip"].key, "the leg must have had a key, or this proves nothing"
    assert _records(tmp_path) == []


def test_a_dirty_tree_gives_no_key(tmp_path: Path, repo: Path) -> None:
    leg = model.load(write_table(tmp_path / "legs.toml", _leg("a", "scripts/leg.sh"))).legs["a"]
    store = _store(repo, tmp_path / "run")
    assert store.key(leg, "scripts/leg.sh"), "a clean tree must give a key (the control)"
    (repo / "stray.txt").write_text("x\n", encoding="utf-8")
    assert store.key(leg, "scripts/leg.sh") is None


def test_check_mode_and_uncacheable_legs_get_no_key(tmp_path: Path, repo: Path) -> None:
    legs = _leg("a", "scripts/leg.sh") + _leg("b", "scripts/leg.sh --b") + "cacheable = false\n"
    table = model.load(write_table(tmp_path / "legs.toml", legs))
    store = _store(repo, tmp_path / "run")
    assert store.key(table.legs["b"], "scripts/leg.sh --b") is None
    store.mode = "check"
    assert store.key(table.legs["a"], "scripts/leg.sh") is None


def test_the_second_run_of_a_passed_leg_is_reused(tmp_path: Path, repo: Path) -> None:
    first = _schedule(tmp_path, repo, _leg("a", "exit 0"), tmp_path / "run1")
    assert first["a"].verdict == V.PASS
    assert len(_records(tmp_path)) == 1
    second = _schedule(tmp_path, repo, _leg("a", "exit 0"), tmp_path / "run2")
    assert second["a"].verdict == V.REUSED
    assert second["a"].reused_from == str(tmp_path / "run1")


def _cli_run(tmp_path: Path, repo: Path, out: str, *extra: str) -> int:
    args = cli._parser().parse_args(
        [
            "prep",
            "--expect-head",
            git(repo, "rev-parse", "HEAD"),
            "--out",
            str(tmp_path / out),
            "--legs",
            str(tmp_path / "legs.toml"),
            *extra,
        ]
    )
    return int(cli._run(args))


def test_a_red_verdict_on_a_stored_pass_key_fails_the_run_naming_both_runs(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "REPO", repo)
    monkeypatch.setattr(cli.os, "nice", lambda _n: 0)
    monkeypatch.setenv("OT_HOST_COORD_DIR", "")
    monkeypatch.setenv("OT_PIPELINE_LOAD_INTERVAL_S", "0.2")
    # The leg reads a file outside the tree, so its key misses an input: the planted defect.
    flag = tmp_path / "outside-input"
    write_table(tmp_path / "legs.toml", _leg("a", f"test ! -e {flag}"))
    assert _cli_run(tmp_path, repo, "run1") == 0
    assert len(_records(tmp_path)) == 1
    flag.write_text("now red\n", encoding="utf-8")
    assert _cli_run(tmp_path, repo, "run2", "--no-reuse") == 1
    verdict = (tmp_path / "run2" / "verdict.txt").read_text(encoding="utf-8")
    assert "TRIPWIRE" in verdict
    assert str(tmp_path / "run1") in verdict
    assert str(tmp_path / "run2") in verdict


def test_no_reuse_runs_the_leg_and_still_records_its_pass(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "REPO", repo)
    monkeypatch.setattr(cli.os, "nice", lambda _n: 0)
    monkeypatch.setenv("OT_HOST_COORD_DIR", "")
    monkeypatch.setenv("OT_PIPELINE_LOAD_INTERVAL_S", "0.2")
    write_table(tmp_path / "legs.toml", _leg("a", "exit 0"))
    assert _cli_run(tmp_path, repo, "run1", "--no-reuse") == 0
    assert len(_records(tmp_path)) == 1, "--no-reuse must still record a PASS"
    assert _cli_run(tmp_path, repo, "run2", "--no-reuse") == 0
    timeline = (tmp_path / "run2" / "timeline.tsv").read_text(encoding="utf-8")
    assert "REUSED" not in timeline
    assert "PASS" in timeline


class _Clock:
    """A stand-in for ``cache.dt``: ``datetime.now`` answers a fixed UTC instant."""

    UTC = dt.UTC

    def __init__(self, when: dt.datetime) -> None:
        moment = when

        class _DateTime:
            @staticmethod
            def now(tz: dt.tzinfo | None = None) -> dt.datetime:
                return moment

        self.datetime = _DateTime


def test_a_scan_leg_key_moves_with_the_utc_day(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-014: an advisory verdict ages daily, so the key of a ``scan`` leg must not cross days."""
    legs = _leg("scan", "scripts/leg.sh") + 'env_class = "scan"\n'
    leg = model.load(write_table(tmp_path / "legs.toml", legs)).legs["scan"]
    store = _store(repo, tmp_path / "run")

    def key_on(day: int, hour: int) -> str:
        when = dt.datetime(2026, 12, day, hour, 0, tzinfo=dt.UTC)
        monkeypatch.setattr(cache, "dt", _Clock(when))
        key = store.key(leg, "scripts/leg.sh")
        assert key
        return str(key)

    assert key_on(20, 1) == key_on(20, 23), "the same UTC day keeps the key (the control)"
    assert key_on(20, 23) != key_on(21, 0)
