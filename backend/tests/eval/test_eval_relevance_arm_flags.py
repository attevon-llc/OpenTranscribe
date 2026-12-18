"""The ``--surface search`` relevance-arm flags: each sets its knob, is recorded, and is honoured (#1076 SQ-R).

Three ways an arm sweep yields a clean table of wrong conclusions, one group of tests each:

1. **A flag that sets nothing, or the wrong thing.** Every flag is checked against the setting
   it names, and against the knobs it must leave alone.
2. **A result that cannot name its arm.** The run records every knob in force, flags or not.
3. **The fusion flags accepted and dropped.** ``--surface search`` used to call the service with
   ``fusion=None``, so an arm 4 run scored the default pipeline under another arm's name.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import settings
from app.services.search.fusion import FusionConfig

pytestmark = [pytest.mark.unit]


def _rag_bench() -> SimpleNamespace:
    scripts_dir = Path(__file__).resolve().parents[3] / "scripts" / "bench"
    sys.path.insert(0, str(scripts_dir))
    try:
        from rag_bench import compare
        from rag_bench import fusion
        from rag_bench import parser
        from rag_bench import relevance_arms
        from rag_bench import search_surface
    finally:
        sys.path.remove(str(scripts_dir))
    return SimpleNamespace(
        compare=compare, fusion=fusion, parser=parser, arms=relevance_arms, surface=search_surface
    )


_RB = _rag_bench()

_DEFAULTS = {
    "SEARCH_BOOST_TITLE": 2.0,
    "SEARCH_BOOST_SPEAKER": 3.0,
    "SEARCH_SUMMARY_RRF_WEIGHT": 0.0,
    "SEARCH_RECENCY_ENABLED": False,
    "SEARCH_RECENCY_SCALE_DAYS": 180,
    "SEARCH_RECENCY_DECAY": 0.5,
    "SEARCH_FILE_SCORE_BETA": 0.0,
    "SEARCH_MAX_OVERFETCH": 1000,
    "SEARCH_HYBRID_PAGINATION_DEPTH": 0,
    "SEARCH_REQUEST_CACHE": True,
    "SEARCH_HYBRID_BM25_EXACT_ONLY": False,
    "SEARCH_PROFILE": False,
}


@pytest.fixture(autouse=True)
def _restore_knobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register every knob with monkeypatch so a test that sets one cannot leak it."""
    for name in _DEFAULTS:
        monkeypatch.setattr(settings, name, getattr(settings, name))


def _parse(*argv: str) -> Any:
    return _RB.parser.build_parser().parse_args(["--surface", "search", *argv])


def test_the_knob_table_covers_exactly_the_arm_settings() -> None:
    assert set(_RB.arms.ARM_SETTINGS.values()) == set(_DEFAULTS)


@pytest.mark.parametrize(
    ("flags", "setting", "value"),
    [
        (["--boost-title", "4"], "SEARCH_BOOST_TITLE", 4.0),
        (["--boost-speaker", "1"], "SEARCH_BOOST_SPEAKER", 1.0),
        (["--summary-rrf-weight", "0.5"], "SEARCH_SUMMARY_RRF_WEIGHT", 0.5),
        (["--recency"], "SEARCH_RECENCY_ENABLED", True),
        (["--recency-scale-days", "30"], "SEARCH_RECENCY_SCALE_DAYS", 30),
        (["--recency-decay", "0.25"], "SEARCH_RECENCY_DECAY", 0.25),
        (["--file-score-beta", "0.005"], "SEARCH_FILE_SCORE_BETA", 0.005),
        (["--max-overfetch", "5000"], "SEARCH_MAX_OVERFETCH", 5000),
        (["--pagination-depth", "600"], "SEARCH_HYBRID_PAGINATION_DEPTH", 600),
        (["--no-request-cache"], "SEARCH_REQUEST_CACHE", False),
        (["--bm25-exact-only"], "SEARCH_HYBRID_BM25_EXACT_ONLY", True),
        (["--search-profile"], "SEARCH_PROFILE", True),
    ],
)
def test_a_flag_sets_its_knob_and_leaves_the_others(
    flags: list[str], setting: str, value: Any
) -> None:
    record = _RB.arms.apply_relevance_arms(_parse(*flags), settings)
    assert record == {**_DEFAULTS, setting: value}
    assert getattr(settings, setting) == value


def test_no_flag_changes_nothing_and_still_records_the_defaults() -> None:
    assert _RB.arms.apply_relevance_arms(_parse(), settings) == _DEFAULTS


def test_no_recency_turns_an_env_enabled_decay_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_RECENCY_ENABLED", True)
    record = _RB.arms.apply_relevance_arms(_parse("--no-recency"), settings)
    assert record["SEARCH_RECENCY_ENABLED"] is False


@pytest.mark.parametrize(
    "flags",
    [
        ["--boost-title", "0"],
        ["--recency-decay", "1"],
        ["--file-score-beta", "-1"],
        ["--max-overfetch", "20000"],
        ["--pagination-depth", "-1"],
    ],
)
def test_a_value_the_settings_refuse_stops_the_run(flags: list[str]) -> None:
    with pytest.raises(SystemExit, match="Unusable relevance-arm flag"):
        _RB.arms.apply_relevance_arms(_parse(*flags), settings)
    assert {name: getattr(settings, name) for name in _DEFAULTS} == _DEFAULTS


def test_the_chat_surface_refuses_an_arm_flag_it_would_ignore() -> None:
    args = _RB.parser.build_parser().parse_args(["--boost-title", "4"])
    with pytest.raises(SystemExit, match="--surface search only"):
        _RB.arms.refuse_off_surface(args)


def test_the_chat_surface_without_an_arm_flag_is_untouched() -> None:
    assert _RB.arms.refuse_off_surface(_RB.parser.build_parser().parse_args([])) is None


def test_the_search_surface_accepts_an_arm_flag() -> None:
    assert _RB.arms.refuse_off_surface(_parse("--boost-title", "4")) is None


class _Service:
    def __init__(self) -> None:
        self.fusion: list[Any] = []

    def search(self, query: str, user_id: int, **kwargs: Any) -> str:
        self.fusion.append(kwargs["fusion"])
        return "response"


def test_a_fusion_flag_reaches_the_service_call() -> None:
    args = _parse("--fusion", "rrf", "--rank-constant", "60")
    service = _Service()
    search = _RB.surface.make_search(service, 7, None, _RB.fusion.build_fusion(args))
    search("budget", page=1, page_size=20, search_mode="hybrid")
    assert service.fusion == [FusionConfig(strategy="rrf", rank_constant=60)]


def test_no_fusion_flag_leaves_the_deployments_default() -> None:
    service = _Service()
    search = _RB.surface.make_search(service, 7, None, _RB.fusion.build_fusion(_parse()))
    search("budget", page=1, page_size=20, search_mode="hybrid")
    assert service.fusion == [None]


def test_the_arm_record_names_the_fusion_pipeline_in_force() -> None:
    default = _RB.surface.arm_record(_DEFAULTS, None)
    assert default == {**_DEFAULTS, "fusion": FusionConfig.default().slug()}
    arm = _RB.surface.arm_record(_DEFAULTS, FusionConfig(strategy="rrf", rank_constant=60))
    assert arm["fusion"] == "rrf-60"


class TestCompareOnlyOnTheSearchSurface:
    """``--compare-only`` pairs two search runs per mode, so an arm gets its CI (#1076 SQ-R)."""

    @staticmethod
    def _write(
        tmp_path: Path, name: str, scores: dict[str, list[float]], surface: str = "search"
    ) -> Path:
        def rows(values: list[float]) -> list[dict]:
            return [
                {
                    "query_id": f"q{i}",
                    "corpus": "qmsum",
                    "query_class": "lookup",
                    "scores": {"nDCG@10": value},
                }
                for i, value in enumerate(values)
            ]

        payload: dict = {"surface": surface}
        if surface == "search":
            payload["modes"] = {mode: {"per_query": rows(v)} for mode, v in scores.items()}
        else:
            payload["retrieval_per_query"] = rows(scores["chat"])
        directory = tmp_path / name
        directory.mkdir()
        (directory / "metrics.json").write_text(json.dumps(payload))
        return directory

    def _compare(self, a: Path, b: Path) -> int:
        args = _RB.parser.build_parser().parse_args(["--compare-only", str(a), str(b)])
        code: int = _RB.compare.run_compare_only(args)
        return code

    def test_each_mode_is_paired_with_its_own_counterpart(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        control = self._write(
            tmp_path, "control", {"hybrid": [0.1, 0.2, 0.3, 0.4], "keyword": [0.5, 0.5, 0.5, 0.5]}
        )
        arm = self._write(
            tmp_path, "arm", {"hybrid": [0.2, 0.3, 0.4, 0.5], "keyword": [0.5, 0.5, 0.5, 0.5]}
        )
        assert self._compare(control, arm) == 0
        out = capsys.readouterr().out
        assert "[search/hybrid]" in out and "[search/keyword]" in out
        hybrid_block = out.split("[search/hybrid]")[1].split("[search/keyword]")[0]
        assert "+0.1000" in hybrid_block
        assert "+0.1000" not in out.split("[search/keyword]")[1]

    def test_a_search_run_does_not_compare_with_a_chat_run(self, tmp_path: Path) -> None:
        search = self._write(tmp_path, "s", {"hybrid": [0.1, 0.2]})
        chat = self._write(tmp_path, "c", {"chat": [0.1, 0.2]}, surface="chat")
        assert self._compare(search, chat) == 3

    def test_a_chat_pair_still_prints_one_unlabelled_table(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        a = self._write(tmp_path, "a", {"chat": [0.1, 0.2, 0.3]}, surface="chat")
        b = self._write(tmp_path, "b", {"chat": [0.2, 0.3, 0.4]}, surface="chat")
        assert self._compare(a, b) == 0
        assert "queries\n" in capsys.readouterr().out
