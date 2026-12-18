"""The scale-dataset isolation guard proves its target; a flag alone, or a port check, is not proof."""

from __future__ import annotations

import pytest

from app.scripts.scale_dataset import cli
from app.scripts.scale_dataset.isolation import NotIsolatedError
from app.scripts.scale_dataset.isolation import require_isolated_target

FRESH_ENV = {
    "OTLOAD_TARGET_FRESH": "perf",
    "OTLOAD_TARGET_PROJECT": "otfresh-perf",
    "OTLOAD_TARGET_PG": "localhost:15432",
    "OTLOAD_TARGET_OS": "localhost:19200",
    "OTLOAD_TARGET_MINIO": "localhost:19000",
    "POSTGRES_HOST": "localhost",
    "POSTGRES_PORT": "15432",
    "OPENSEARCH_HOST": "localhost",
    "OPENSEARCH_PORT": "19200",
    "MINIO_HOST": "localhost",
    "MINIO_PORT": "19000",
}

# What a backend container of the live dev stack sees (docker-compose.yml): compose-internal names.
LIVE_CONTAINER_ENV = {
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "OPENSEARCH_HOST": "opensearch",
    "OPENSEARCH_PORT": "9200",
    "MINIO_HOST": "minio",
    "MINIO_PORT": "9000",
}

THROWAWAY_ENV = {
    "OT_THROWAWAY_PG": "127.0.0.1:40123/transcribe_test",
    "POSTGRES_HOST": "127.0.0.1",
    "POSTGRES_PORT": "40123",
    "POSTGRES_DB": "transcribe_test",
}


def test_a_proven_fresh_stack_is_accepted() -> None:
    assert require_isolated_target("perf", False, FRESH_ENV) == "fresh:perf"


def test_the_live_dev_containers_identity_is_refused_even_when_declared_fresh() -> None:
    with pytest.raises(NotIsolatedError):
        require_isolated_target("anything", False, LIVE_CONTAINER_ENV)


def test_a_forged_name_without_the_wrappers_ports_is_refused() -> None:
    env = {
        **LIVE_CONTAINER_ENV,
        "OTLOAD_TARGET_FRESH": "perf",
        "OTLOAD_TARGET_PROJECT": "otfresh-perf",
    }
    with pytest.raises(NotIsolatedError):
        require_isolated_target("perf", False, env)


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("POSTGRES_PORT", "5432"),  # connects somewhere the wrapper did not prove
        ("OPENSEARCH_PORT", "9200"),
        ("MINIO_HOST", "minio"),
        ("OTLOAD_TARGET_PROJECT", "opentranscribe"),  # the live compose project
        ("OTLOAD_TARGET_FRESH", "other"),
    ],
)
def test_any_one_mismatch_between_proof_and_connection_is_refused(var: str, value: str) -> None:
    with pytest.raises(NotIsolatedError):
        require_isolated_target("perf", False, {**FRESH_ENV, var: value})


def test_the_name_must_be_the_proven_stack() -> None:
    with pytest.raises(NotIsolatedError):
        require_isolated_target("someone-else", False, FRESH_ENV)


def test_a_throwaway_flag_needs_the_provisioned_database() -> None:
    assert require_isolated_target(None, True, THROWAWAY_ENV) == "throwaway-db"
    with pytest.raises(NotIsolatedError):
        require_isolated_target(
            None, True, {k: v for k, v in THROWAWAY_ENV.items() if k != "OT_THROWAWAY_PG"}
        )
    with pytest.raises(NotIsolatedError):
        require_isolated_target(None, True, {**THROWAWAY_ENV, "POSTGRES_PORT": "5432"})
    with pytest.raises(NotIsolatedError):
        require_isolated_target(None, True, {**THROWAWAY_ENV, "OPENSEARCH_HOST": "opensearch"})


def test_the_entry_point_refuses_inside_a_live_container(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in FRESH_ENV:
        monkeypatch.delenv(key, raising=False)
    for key, value in LIVE_CONTAINER_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        cli, "_stack", lambda: pytest.fail("connected before the target was proven")
    )
    for argv in (
        ["clean", "--fresh", "x", "--dataset", "d", "--yes"],
        ["restore", "--fresh", "x", "--name", "n"],
        ["build", "--fresh", "x", "--dataset", "d", "--tier", "S", "--bundle", "b"],
    ):
        with pytest.raises(NotIsolatedError):
            cli.main(argv)
