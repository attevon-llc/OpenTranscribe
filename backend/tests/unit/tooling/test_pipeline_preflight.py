"""scripts/pipeline/preflight.py and the ``pre`` leg: stack legs wait for cheap checks (plan item 7).

The checks are read-only and each one repeats, in full, in the leg that owns it, so a green ``pre``
skips nothing. Every check here has a planted-red case: it must fail on the defect it guards.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
preflight = load("preflight")
scenarios = load("scenarios")
cli = load("cli")

pytestmark = pytest.mark.unit

REPO = PIPELINE.parents[1]
Call = tuple[list[str], Path]


class Fake:
    """A runner that records every call and answers by the first matching rule (default exit 0)."""

    def __init__(self, *rules: tuple[str, int, str]) -> None:
        self.rules = rules
        self.calls: list[Call] = []

    def __call__(self, argv: list[str], cwd: Path, env: Mapping[str, str]) -> tuple[int, str]:
        self.calls.append((argv, cwd))
        text = " ".join(argv)
        for needle, code, out in self.rules:
            if needle in text:
                return code, out
        return 0, "687 tests collected in 2.95s"


def _stack_legs(table: Any) -> list[str]:
    """Legs that start a stack or hold a card, a port block, the stock ports or the browser."""
    held = ("gpu", "ports:", "stock", "browser")
    return [
        leg.id
        for leg in table.legs.values()
        if leg.id != "pre" and any(r.startswith(held) for r in leg.resources)
    ]


def _unguarded(table: Any) -> list[str]:
    def reaches_pre(leg_id: str, seen: set[str]) -> bool:
        if leg_id in seen:
            return False
        seen.add(leg_id)
        deps = table.legs[leg_id].order_deps
        return "pre" in deps or any(reaches_pre(d, seen) for d in deps)

    return [i for i in _stack_legs(table) if not reaches_pre(i, set())]


def test_every_stack_leg_of_prep_and_round_waits_for_pre() -> None:
    table = model.load(PIPELINE / "legs.toml")
    table = scenarios.expand(table, ["D", "B-stock", "A-std", "A-tiny", "C", "H"])
    assert {"test", "2b", "2c", "2d", "llm-real", "3-pki", "rh-A-std", "rh-H"} <= set(
        _stack_legs(table)
    ), "the control: the helper does find the stack legs"
    assert _unguarded(table) == []


def test_a_stack_leg_without_the_dependency_is_found_by_the_guard() -> None:
    """The planted case: a GPU leg that does not wait for pre."""
    table = model.Table(
        {
            "pre": model.Leg("pre", "", "true", ("prep",), 10, 1),
            "g": model.Leg("g", "", "true", ("prep",), 10, 1, resources=("gpu",)),
            "ok": model.Leg("ok", "", "true", ("prep",), 10, 1, resources=("gpu",), deps=("pre",)),
        },
        {},
    )
    assert _unguarded(table) == ["g"]


def test_stage_one_legs_do_not_wait_for_pre() -> None:
    """Hooks, the 1.1e legs, 1.2 and build start at once: pre only gates what needs a stack."""
    table = model.load(PIPELINE / "legs.toml")
    for leg_id in (
        "1.1",
        "1.1b",
        "1.1e-lint",
        "1.1e-test",
        "1.1e-doc",
        "1.2",
        "1.8",
        "1.10",
        "build",
        "scan",
    ):
        assert "pre" not in table.legs[leg_id].order_deps, leg_id
    pre = table.legs["pre"]
    assert pre.order_deps == () and not pre.cacheable
    assert pre.modes == ("prep", "round")
    assert pre.sharded, "it is granted the slots the test leg will get, so it can check them"


def test_the_pre_leg_runs_the_preflight_subcommand() -> None:
    table = model.load(PIPELINE / "legs.toml")
    assert table.legs["pre"].command == "scripts/pipeline/ot-pipeline preflight"
    assert (PIPELINE / "ot-pipeline").is_file()


def test_the_preflight_subcommand_reports_and_returns_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    outcomes = [preflight.Outcome("a", True, "fine"), preflight.Outcome("b", False, "broken")]
    monkeypatch.setattr(preflight, "run_all", lambda repo, legs: outcomes)
    assert cli.main(["preflight"]) == 1
    out = capsys.readouterr().out
    assert "PASS a: fine" in out and "FAIL b: broken" in out
    monkeypatch.setattr(preflight, "run_all", lambda repo, legs: outcomes[:1])
    assert cli.main(["preflight"]) == 0


# -- generators --------------------------------------------------------------------------------


def test_generators_run_every_current_hook_on_their_own_lock() -> None:
    fake = Fake()
    done = preflight.generators(REPO, {}, fake)
    assert done.ok, done
    ran = [c[0] for c in fake.calls]
    hooks_run = sorted(a[a.index("run") + 1] for a in ran)
    assert hooks_run == sorted(
        h.hook_id for h in preflight.hooks.hook_legs() if h.hook_id.endswith("-current")
    )
    assert "queue-map-current" in hooks_run
    assert all(any("locks/pre-" in part for part in a) for a in ran), "never the shard's lock"


def test_a_stale_generated_file_fails_the_generators_check() -> None:
    fake = Fake(("queue-map-current", 1, "queue map page is stale"))
    done = preflight.generators(REPO, {}, fake)
    assert not done.ok
    assert "queue-map-current (exit 1): queue map page is stale" in done.detail
    assert "helm-docs-current" not in done.detail, "only the red hook is named"


# -- collect -----------------------------------------------------------------------------------


def test_collect_runs_the_three_suites_and_counts_them() -> None:
    fake = Fake()
    done = preflight.collect(REPO, {}, fake)
    assert done.ok and done.detail == "unit 687, integration 687, e2e 687"
    joined = [" ".join(a) for a, _ in fake.calls]
    assert any("tests/unit" in j for j in joined) and any("tests/integration" in j for j in joined)
    e2e = next(j for j in joined if "backend/tests/e2e/" in j)
    base = int(e2e.split("--base-url http://127.0.0.1:")[1].split()[0])
    back = int(e2e.split("--backend-url http://127.0.0.1:")[1].split()[0])
    assert back == base + 1, "the suite refuses a base and backend that are not one stack"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("687 tests collected in 2.95s", 687),
        ("3/10 tests collected (7 deselected) in 0.5s", 3),
        ("tests/unit/a.py::test_x\ntests/unit/a.py::test_y[1]\ntests/unit/b.py::T::test_z\n", 3),
        (
            "organization-residue: not applicable\ntests/unit/a.py: 12\ntests/unit/b.py: 5\n\n-- Docs: x",
            17,
        ),
        ("DeprecationWarning: tagMap is deprecated.\n\n-- Docs: https://docs.pytest.org", 0),
    ],
    ids=["summary", "summary-deselected", "node-ids", "per-file-counts", "nothing"],
)
def test_collect_counts_what_pytest_printed_in_every_verbosity(output: str, expected: int) -> None:
    """The project's addopts has -q, so ``--collect-only -q`` prints counts per file or node ids."""
    done = preflight.collect(REPO, {}, Fake(("pytest", 0, output)))
    assert done.ok is (expected > 0), done
    if expected:
        assert done.detail == f"unit {expected}, integration {expected}, e2e {expected}"


@pytest.mark.parametrize(
    ("rule", "named"),
    [
        (("tests/integration", 2, "ImportError while importing test module"), "integration"),
        (("tests/unit", 0, "no tests collected"), "unit"),
        (("backend/tests/e2e/", 3, "E2E preflight: no stack"), "e2e"),
    ],
    ids=["import-error", "collected-nothing", "refused-to-start"],
)
def test_a_suite_that_does_not_collect_fails(rule: tuple[str, int, str], named: str) -> None:
    done = preflight.collect(REPO, {}, Fake(rule))
    assert not done.ok
    assert f"{named} (exit" in done.detail


# -- gpu ---------------------------------------------------------------------------------------


def test_gpu_checks_each_granted_card_with_the_shards_planned_on_it() -> None:
    fake = Fake()
    done = preflight.gpu(REPO, {"OT_TEST_SHARD_CARDS": "2 2 1"}, fake)
    assert done.ok, done
    calls = sorted(" ".join(a[-6:]) for a, _ in fake.calls)
    assert calls == ["check 1 --holders 1 --lazy 0", "check 2 --holders 2 --lazy 0"]


def test_gpu_checks_the_lazy_shards_the_grant_names() -> None:
    """Three stacks on the A6000 fit only when the grant puts one on the lazy profile."""
    fake = Fake()
    env = {"OT_TEST_SHARD_CARDS": "2 2 1 2", "OT_TEST_SHARD_KINDS": "own own own lazy"}
    done = preflight.gpu(REPO, env, fake)
    assert done.ok, done
    calls = sorted(" ".join(a[-6:]) for a, _ in fake.calls)
    assert calls == ["check 1 --holders 1 --lazy 0", "check 2 --holders 3 --lazy 1"]
    assert "1 lazy" in done.detail


def test_gpu_fails_when_the_kinds_do_not_match_the_cards() -> None:
    env = {"OT_TEST_SHARD_CARDS": "2 2 1 2", "OT_TEST_SHARD_KINDS": "own lazy"}
    done = preflight.gpu(REPO, env, Fake())
    assert not done.ok and "OT_TEST_SHARD_KINDS" in done.detail


def test_gpu_fails_when_a_card_cannot_hold_its_shards() -> None:
    fake = Fake(("check 2 --holders 2 --lazy 0", 1, "GPU 2 holds 1 stack(s), 2 asked"))
    done = preflight.gpu(REPO, {"OT_TEST_SHARD_CARDS": "2 2"}, fake)
    assert not done.ok and "GPU 2 cannot hold 2 stack(s) (exit 1)" in done.detail


def test_gpu_fails_without_a_grant() -> None:
    done = preflight.gpu(REPO, {}, Fake())
    assert not done.ok and "OT_TEST_SHARD_CARDS" in done.detail


# -- ports -------------------------------------------------------------------------------------


def test_ports_probes_every_block_the_stack_legs_hold_and_only_the_planned_shards() -> None:
    fake = Fake()
    done = preflight.ports(REPO, {"OT_TEST_SHARD_CARDS": "1 2"}, fake, PIPELINE / "legs.toml")
    assert done.ok, done
    probed = {a[-1] for a, _ in fake.calls if "probe" in a}
    assert {"test-1", "test-2", "smoke-b", "smoke-c", "smoke-d", "llm", "pki"} <= probed
    assert "test-3" not in probed, "two shards hold two blocks"
    assert any(a[-1] == "check" for a, _ in fake.calls), "the overlap check runs too"


def test_a_bound_port_block_fails_the_ports_check() -> None:
    fake = Fake(("probe test-2", 1, "port_blocks: block test-2: frontend=5573 is already bound"))
    done = preflight.ports(REPO, {"OT_TEST_SHARD_CARDS": "1 2"}, fake, PIPELINE / "legs.toml")
    assert not done.ok and "block test-2 (exit 1)" in done.detail
    assert "test-1" not in done.detail


def test_overlapping_blocks_fail_the_ports_check() -> None:
    done = preflight.ports(
        REPO,
        {},
        Fake(("port_blocks.py check", 1, "test-1 and smoke-b share 5473")),
        PIPELINE / "legs.toml",
    )
    assert not done.ok and "blocks overlap" in done.detail


# -- images ------------------------------------------------------------------------------------


def _compose(tmp_path: Path) -> Path:
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  db:\n    image: postgres:17@sha256:abc\n  app:\n    image: ${OT_IMAGE:-x}\n"
        "  cache:\n    image: redis:8\n",
        encoding="utf-8",
    )
    return tmp_path


def test_image_references_take_only_literal_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "IMAGE_FILES", ("docker-compose.yml",))
    assert preflight.image_references(_compose(tmp_path)) == ["postgres:17@sha256:abc", "redis:8"]


def test_the_shipped_image_files_exist_and_name_images() -> None:
    refs = preflight.image_references(REPO)
    assert all((REPO / name).is_file() for name in preflight.IMAGE_FILES)
    assert any(r.startswith("postgres:") for r in refs) and all("${" not in r for r in refs)


def test_a_missing_image_is_pulled_and_an_unpullable_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "IMAGE_FILES", ("docker-compose.yml",))
    repo = _compose(tmp_path)
    pulls = Fake(("image inspect", 1, ""))  # not local, and pull answers 0
    done = preflight.images(repo, {}, pulls)
    assert done.ok
    assert sum("pull" in c[0] for c in pulls.calls) == 2
    broken = Fake(("image inspect", 1, ""), ("pull -q redis:8", 1, "denied"))
    red = preflight.images(repo, {}, broken)
    assert not red.ok and "cannot pull redis:8" in red.detail
    local = Fake(("image inspect", 0, "sha256:1"))
    assert preflight.images(repo, {}, local).ok
    assert not any("pull" in c[0] for c in local.calls), "a local image is never pulled"


def test_run_all_runs_every_check_and_report_is_red_when_one_is_red(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The images check writes its record under the repo it is given: it is covered above, on a tmp repo.
    monkeypatch.setattr(
        preflight, "images", lambda repo, env, run: preflight.Outcome("images", True, "")
    )
    fake = Fake(("queue-map-current", 1, "stale"))
    outcomes = preflight.run_all(REPO, PIPELINE / "legs.toml", {"OT_TEST_SHARD_CARDS": "2 2"}, fake)
    assert [o.name for o in outcomes] == ["generators", "collect", "gpu", "ports", "images"]
    assert preflight.report(outcomes) == 1
    assert "FAIL generators" in capsys.readouterr().out
    assert [o.ok for o in outcomes] == [False, True, True, True, True]
