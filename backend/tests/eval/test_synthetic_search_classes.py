"""known_item / operator query classes and the scale profile (#1076 SQ-E), on a small org."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pytest

from tests.eval.synthetic.corpus import SCALE_FILES
from tests.eval.synthetic.corpus import build_corpus
from tests.eval.synthetic.corpus import default_config
from tests.eval.synthetic.corpus import scale_config
from tests.eval.synthetic.known_item import plan_known_item
from tests.eval.synthetic.known_item import session_title
from tests.eval.synthetic.operators import plan_operator
from tests.eval.synthetic.org import build_org
from tests.eval.synthetic.rng import Rng

pytestmark = [pytest.mark.unit]

SMALL = {"meetings": 60, "meetings_per_team": 30, "shard_size": 25}


@pytest.fixture(scope="module")
def org():
    return build_org(default_config(**SMALL))


def test_known_item_gold_is_one_file_whose_title_the_query_names(org) -> None:
    queries = plan_known_item(org, Rng(1), 15)
    assert len(queries) == 15
    for query in queries:
        assert len(query.gold_files) == 1
        session = org.session_by_uuid(query.gold_files[0])
        words = query.text.lower().split()
        title = session_title(org, session).lower()
        assert all(word in title for word in words), (query.text, title)
        assert query.query_class == "known_item"


def test_known_item_is_deterministic_and_seed_sensitive(org) -> None:
    first = [q.text for q in plan_known_item(org, Rng(7), 10)]
    assert first == [q.text for q in plan_known_item(org, Rng(7), 10)]
    assert first != [q.text for q in plan_known_item(org, Rng(8), 10)]


def test_session_title_matches_what_the_renderer_writes(tmp_path: Path) -> None:
    config = default_config(**SMALL, queries={"known_item": 5})
    build_corpus(config, tmp_path)
    org = build_org(config)
    rendered = {
        row["meeting_key"]: row["title"]
        for shard in sorted((tmp_path / "meetings").glob("*.jsonl"))
        for row in map(json.loads, shard.read_text(encoding="utf-8").splitlines())
    }
    for session in org.sessions:
        assert rendered[session.meeting_key] == session_title(org, session)
    queries = [
        json.loads(line)
        for line in (tmp_path / "queries.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert sum(q["query_class"] == "known_item" for q in queries) == 5


def test_operator_gold_is_the_exact_metadata_set(org) -> None:
    queries = plan_operator(org, Rng(3), 30)
    by_date = defaultdict(set)
    for session in org.sessions:
        by_date[session.date].add(session.file_uuid)
    rules = {q.rule for q in queries}
    assert len(rules) == 3
    for query in queries:
        assert query.gold_files, query.text
        if query.text.startswith("date:"):
            assert set(query.gold_files) == by_date[query.text.removeprefix("date:")]
        elif "date:" in query.text:
            date = query.text.rsplit("date:", 1)[1]
            assert set(query.gold_files) <= by_date[date]
        else:
            teams = {org.session_by_uuid(f).team_id for f in query.gold_files}
            assert teams == {query.team_id}


def test_the_default_corpus_is_unchanged_by_the_new_classes() -> None:
    config = default_config(**SMALL)
    assert "known_item" not in config["queries"]
    assert "operator" not in config["queries"]


def test_scale_profile_is_ten_thousand_files_and_overridable() -> None:
    assert scale_config()["meetings"] == SCALE_FILES == 10_000
    assert scale_config()["corpus_id"] == "otsynth-scale-v1"
    assert scale_config(meetings=50)["meetings"] == 50
    assert scale_config()["seed"] == default_config()["seed"]
