"""``scale_dataset`` subcommands: parsing, isolation refusal and the plan output (plan section 7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.scripts.scale_dataset import cli
from app.scripts.scale_dataset.cli_args import build_parser
from app.scripts.scale_dataset.isolation import NotIsolatedError

SUBS = [
    "plan",
    "seed-synthetic",
    "seed-export",
    "build",
    "verify",
    "snapshot",
    "restore",
    "reset-run",
    "clean",
    "seed-rows",
]


def test_every_subcommand_the_plan_names_exists() -> None:
    parser = build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert action.choices is not None
    assert sorted(action.choices) == sorted(SUBS)


def test_build_needs_exactly_one_of_tier_or_users(capsys: pytest.CaptureFixture[str]) -> None:
    base = ["build", "--fresh", "f", "--dataset", "d", "--bundle", "b"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(base)
    with pytest.raises(SystemExit):
        build_parser().parse_args([*base, "--tier", "S", "--users", "3"])
    assert build_parser().parse_args([*base, "--tier", "S"]).tier == "S"
    capsys.readouterr()


def test_every_writing_subcommand_refuses_an_undeclared_target() -> None:
    for argv in (
        ["build", "--dataset", "d", "--tier", "S", "--bundle", "b"],
        ["clean", "--dataset", "d", "--yes"],
        ["verify", "--dataset", "d"],
        ["snapshot", "--name", "n"],
    ):
        with pytest.raises(NotIsolatedError):
            cli.main(argv)


def test_the_dev_stack_ports_are_refused_even_when_declared_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.scripts.corpus_injection.env import LiveStackRefusedError

    monkeypatch.setenv("POSTGRES_PORT", "5176")
    with pytest.raises(LiveStackRefusedError):
        cli.main(["clean", "--fresh", "f", "--dataset", "d", "--yes"])


def test_plan_prints_exact_counts_without_a_stack(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["plan", "--dataset", "t1", "--users", "12"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert cli.main(["plan", "--dataset", "t1", "--users", "12"]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert first["rows"]["users"] == 12 and first["rows"]["files"] >= 12


def test_plan_for_a_tier_names_the_active_bots(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--results-dir", "x", "plan", "--dataset", "t", "--tier", "S"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["active_bots"] == 5 and out["rows"]["users"] == 10


def test_clean_requires_yes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in {
        "OTLOAD_TARGET_FRESH": "f",
        "OTLOAD_TARGET_PROJECT": "otfresh-f",
        "OTLOAD_TARGET_PG": "localhost:15432",
        "OTLOAD_TARGET_OS": "localhost:19200",
        "OTLOAD_TARGET_MINIO": "localhost:19000",
        "POSTGRES_HOST": "localhost",
        "POSTGRES_PORT": "15432",
        "OPENSEARCH_HOST": "localhost",
        "OPENSEARCH_PORT": "19200",
        "MINIO_HOST": "localhost",
        "MINIO_PORT": "19000",
    }.items():
        monkeypatch.setenv(var, value)
    monkeypatch.setattr(cli, "_stack", lambda: (object(), object()))
    with pytest.raises(SystemExit, match="--yes"):
        cli.main(["--results-dir", str(tmp_path), "clean", "--fresh", "f", "--dataset", "d"])


def test_the_bot_password_comes_only_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.scripts.scale_dataset import dataset_files

    monkeypatch.delenv("OTLOAD_BOT_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="OTLOAD_BOT_PASSWORD"):
        dataset_files.bot_password()
    monkeypatch.setenv("OTLOAD_BOT_PASSWORD", "from-env")
    assert dataset_files.bot_password() == "from-env"
