"""Leg ``prewarm-from``: pull the upgrade-source images the host lacks, never one it already holds."""

from __future__ import annotations

import json
from pathlib import Path

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load

prewarm = load("prewarm")
model = load("model")


class FakeDocker:
    """``docker image inspect`` and ``docker pull`` over a dict of local image ids."""

    def __init__(self, local: dict[str, str], pullable: dict[str, str]) -> None:
        self.local = dict(local)
        self.pullable = pullable
        self.pulled: list[str] = []

    def __call__(self, args: list[str]) -> tuple[int, str]:
        if args[:2] == ["image", "inspect"]:
            ref = args[2]
            return (0, self.local[ref]) if ref in self.local else (1, "")
        if args[0] == "pull":
            ref = args[-1]
            if ref not in self.pullable:
                return 1, ""
            self.pulled.append(ref)
            self.local[ref] = self.pullable[ref]
            return 0, ""
        raise AssertionError(args)


REFS = ["u/opentranscribe-backend:v0.6.1", "u/opentranscribe-frontend:v0.6.1"]


def test_references_name_the_backend_and_frontend_of_every_source() -> None:
    refs = prewarm.references(["v0.6.1", "v0.6.0"], {"DOCKERHUB_USERNAME": "u"})
    assert refs == [
        "u/opentranscribe-backend:v0.6.1",
        "u/opentranscribe-frontend:v0.6.1",
        "u/opentranscribe-backend:v0.6.0",
        "u/opentranscribe-frontend:v0.6.0",
    ]


def test_a_missing_image_is_pulled_and_its_id_recorded(tmp_path: Path) -> None:
    record = tmp_path / "prewarm.json"
    docker = FakeDocker({}, {r: f"sha256:{i}" for i, r in enumerate(REFS)})
    assert prewarm.ensure(REFS, docker, record) == []
    assert docker.pulled == REFS
    assert json.loads(record.read_text()) == {REFS[0]: "sha256:0", REFS[1]: "sha256:1"}


def test_nothing_is_pulled_when_the_recorded_id_matches(tmp_path: Path) -> None:
    record = tmp_path / "prewarm.json"
    ids = {REFS[0]: "sha256:a", REFS[1]: "sha256:b"}
    record.write_text(json.dumps(ids))
    docker = FakeDocker(ids, {})
    assert prewarm.ensure(REFS, docker, record) == []
    assert docker.pulled == []


def test_an_image_the_host_holds_without_a_record_is_kept_not_pulled(tmp_path: Path) -> None:
    docker = FakeDocker({REFS[0]: "sha256:a", REFS[1]: "sha256:b"}, {})
    assert prewarm.ensure(REFS, docker, tmp_path / "prewarm.json") == []
    assert docker.pulled == []


def test_an_image_that_no_longer_matches_its_record_is_pulled_again(tmp_path: Path) -> None:
    record = tmp_path / "prewarm.json"
    record.write_text(json.dumps({REFS[0]: "sha256:old"}))
    docker = FakeDocker({REFS[0]: "sha256:new", REFS[1]: "sha256:b"}, {REFS[0]: "sha256:old"})
    assert prewarm.ensure(REFS, docker, record) == []
    assert docker.pulled == [REFS[0]]


def test_a_failed_pull_is_reported(tmp_path: Path) -> None:
    docker = FakeDocker({REFS[1]: "sha256:b"}, {})
    assert prewarm.ensure(REFS, docker, tmp_path / "prewarm.json") == [REFS[0]]


def test_the_round_has_the_leg() -> None:
    leg = model.load(PIPELINE / "legs.toml").legs["prewarm-from"]
    assert leg.modes == ("round",) and not leg.cacheable
