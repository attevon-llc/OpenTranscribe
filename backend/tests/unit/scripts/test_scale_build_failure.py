"""A build that fails part way leaves a manifest, so ``clean`` can undo it and a rebuild can follow."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from typing import cast

import pytest
from sqlalchemy.engine import Engine

from app.scripts.scale_dataset import build as builder
from app.scripts.scale_dataset import clean as cleaner
from app.scripts.scale_dataset import cli
from app.scripts.scale_dataset import dataset_files as df
from app.scripts.scale_dataset.writers_os import OsRouter
from tests.fixtures.scale_seed_bundle import make_bundle


class FakePg:
    """A PgWriter that commits nothing; ``add`` is where the build dies when told to."""

    def __init__(
        self, _engine: Any, fail_on_call: int | None = None, close_error: bool = False
    ) -> None:
        self.calls, self.fail_on_call, self.close_error = 0, fail_on_call, close_error
        self.written: dict[str, int] = {}
        self.closed = False

    def add(self, rows: Any, force: bool = False) -> None:
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("COPY failed")

    def close(self) -> None:
        self.closed = True
        if self.close_error:
            raise RuntimeError("final flush failed")


class FakeRouter:
    def __init__(self, fail_on_write: int | None = None) -> None:
        self.writes, self.fail_on_write, self.restored = 0, fail_on_write, False

    def prepare(self) -> None:
        pass

    def write(self, docs: Any) -> int:
        self.writes += 1
        if self.writes == self.fail_on_write:
            raise RuntimeError("bulk error")
        return len(docs)

    def restore(self) -> None:
        self.restored = True


_ENGINE = cast(Engine, object())


def _router(fail_on_write: int | None = None) -> OsRouter:
    return cast(OsRouter, FakeRouter(fail_on_write))


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builder, "refuse_existing", lambda *_a: None)
    monkeypatch.setattr(builder, "claim_blocks", lambda _e, counts: dict.fromkeys(counts, 100))
    monkeypatch.setattr(builder, "analyze_tables", lambda *_a: None)
    monkeypatch.setattr(builder, "migration_head", lambda _e: "head")
    monkeypatch.setattr(builder.media_objects, "materialize", lambda *_a: None)


def _ctx(tmp_path: Path) -> Any:
    bundle = make_bundle(tmp_path / "b")
    return builder.make_context("ds1", bundle, None, 3, 0, "x-not-a-hash")


def test_a_failure_after_the_first_commit_leaves_a_provisional_manifest(
    stubbed: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "PgWriter", lambda e: FakePg(e, fail_on_call=2))
    with pytest.raises(RuntimeError, match="COPY failed"):
        builder.run_build(
            _ctx(tmp_path), _ENGINE, tmp_path / "out", media="rows", tier=None, os_router=_router()
        )
    manifest = df.read_manifest(tmp_path / "out", "ds1")
    assert manifest["complete"] is False
    assert manifest["media_mode"] == "rows"
    assert manifest["id_ranges"]["user"][0] == 101
    with pytest.raises(df.DatasetNotFoundError, match="did not finish"):
        df.read_manifest(tmp_path / "out", "ds1", require_complete=True)


def test_the_manifest_exists_before_the_first_row_is_written(
    stubbed: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    class Probe(FakePg):
        def add(self, rows: Any, force: bool = False) -> None:
            seen.append((tmp_path / "out" / "datasets" / "ds1" / "manifest.json").is_file())
            super().add(rows, force)

    monkeypatch.setattr(builder, "PgWriter", Probe)
    builder.run_build(
        _ctx(tmp_path), _ENGINE, tmp_path / "out", media="rows", tier=None, os_router=_router()
    )
    assert seen and all(seen)
    final = json.loads((tmp_path / "out" / "datasets" / "ds1" / "manifest.json").read_text())
    assert final["complete"] is True


def test_clean_uses_the_provisional_manifest_of_a_failed_build(
    stubbed: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "PgWriter", lambda _e: FakePg(_e, fail_on_call=2))
    with pytest.raises(RuntimeError):
        builder.run_build(
            _ctx(tmp_path), _ENGINE, tmp_path / "out", media="stub", tier=None, os_router=_router()
        )
    cleaned: dict[str, Any] = {}
    monkeypatch.setattr(cli, "_stack", lambda: (object(), object()))
    monkeypatch.setattr(cli, "require_isolated_target", lambda *_a, **_k: "fresh:x")
    monkeypatch.setattr(
        cleaner, "clean_dataset", lambda *a, **kw: cleaned.update(kw, dataset=a[3]) or {}
    )
    assert (
        cli.main(
            [
                "--results-dir",
                str(tmp_path / "out"),
                "clean",
                "--fresh",
                "x",
                "--dataset",
                "ds1",
                "--yes",
            ]
        )
        == 0
    )
    assert cleaned == {"drop_objects": True, "dataset": "ds1"}


def test_index_settings_are_restored_when_the_final_postgres_flush_fails(
    stubbed: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = FakeRouter()
    monkeypatch.setattr(builder, "PgWriter", lambda e: FakePg(e, close_error=True))
    with pytest.raises(RuntimeError, match="final flush failed"):
        builder.run_build(
            _ctx(tmp_path),
            _ENGINE,
            tmp_path / "out",
            media="rows",
            tier=None,
            os_router=cast(OsRouter, router),
        )
    assert router.restored


def test_every_alias_is_restored_even_when_the_first_restore_raises() -> None:
    from app.scripts.scale_dataset import writers_os

    class Writer(writers_os.OsWriter):
        def __init__(self, fail: bool) -> None:
            super().__init__(object(), "idx")
            self.fail, self.done = fail, False

        def restore(self) -> None:
            self.done = True
            if self.fail:
                raise RuntimeError("put_settings failed")

    first, second = Writer(True), Writer(False)
    router = writers_os.OsRouter(object(), lambda _org: ("a", "s"))
    router._writers = {"a": first, "b": second}
    with pytest.raises(RuntimeError, match="put_settings failed"):
        router.restore()
    assert first.done and second.done
