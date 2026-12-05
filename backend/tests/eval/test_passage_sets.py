"""Mr. TyDi and CIRAL read like MIRACL: graded qrels, negatives kept, ungraded refused (#1076 SQ-E)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from tests.eval.harness import passage_sets as ps
from tests.eval.harness.corpora import InjectedCorpus
from tests.eval.harness.corpora import load_passage_queries
from tests.eval.harness.file_qrels import gold_file_qrels

pytestmark = [pytest.mark.unit]

ROWS = [
    {"docid": "d1#0", "title": "Tower", "text": "The tower is 324 metres tall."},
    {"docid": "d2#0", "title": "Bridge", "text": "A passage about a bridge."},
    {"docid": "d3#0", "title": "Book", "text": "The book was written in 1851."},
]
TOPICS = "1\thow tall is the tower\n2\twho wrote the book\n"
QRELS = "1\tQ0\td1#0\t1\n1\tQ0\td2#0\t0\n2\tQ0\td3#0\t1\n"


def _jsonl(rows) -> str:
    return "".join(json.dumps(r) + "\n" for r in rows)


def _write_mrtydi(root: Path) -> None:
    base = root / "mrtydi" / "mrtydi-v1.1-xx" / "ir-format-data"
    base.mkdir(parents=True)
    (base / "topics.dev.txt").write_text(TOPICS, encoding="utf-8")
    (base / "qrels.dev.txt").write_text(QRELS, encoding="utf-8")
    (base / "topics.test.txt").write_text("9\tx\n", encoding="utf-8")
    corpus = root / "mrtydi-corpus" / "mrtydi-v1.1-xx"
    corpus.mkdir(parents=True)
    with gzip.open(corpus / "corpus.jsonl.gz", "wt", encoding="utf-8") as handle:
        handle.write(_jsonl(ROWS))


def _write_ciral(root: Path) -> None:
    base = root / "ciral" / "ciral-hausa"
    (base / "topics").mkdir(parents=True)
    (base / "qrels").mkdir(parents=True)
    (base / "topics" / "topics.ciral-v1.0-ha-dev.tsv").write_text(TOPICS, encoding="utf-8")
    (base / "qrels" / "qrels.ciral-v1.0-ha-dev.tsv").write_text(QRELS, encoding="utf-8")
    corpus = root / "ciral-corpus" / "passages-v1.0"
    corpus.mkdir(parents=True)
    (corpus / "hausa_passages.jsonl").write_text(_jsonl(ROWS), encoding="utf-8")


CASES = [
    pytest.param(ps.MRTYDI, "xx", _write_mrtydi, id="mrtydi"),
    pytest.param(ps.CIRAL, "hausa", _write_ciral, id="ciral"),
]


@pytest.mark.parametrize(("layout", "language", "write"), CASES)
def test_subset_keeps_negatives_and_grades(tmp_path, layout, language, write) -> None:
    write(tmp_path)
    topics, qrels, passages = ps.build_subset(layout, tmp_path, language, query_count=1)
    assert topics == {"1": "how tall is the tower"}
    assert qrels == {"1": {"d1#0": 1, "d2#0": 0}}
    assert set(passages) == {"d1#0", "d2#0"}, "the negative passage must stay as a distractor"
    assert passages["d1#0"].title == "Tower"


@pytest.mark.parametrize(("layout", "language", "write"), CASES)
def test_only_positives_become_gold_files(tmp_path, layout, language, write) -> None:
    write(tmp_path)
    corpus = InjectedCorpus(
        key=layout.name,
        name=layout.name,
        version="1",
        license_tier="A",
        root=tmp_path,
        file_uuid_by_meeting={d["docid"]: f"uuid-{d['docid']}" for d in ROWS},
        extra_by_meeting={},
    )
    topics = ps.load_topics(layout, tmp_path, language)
    qrels = ps.load_qrels(layout, tmp_path, language)
    queries = load_passage_queries(corpus, language, topics, qrels)
    first = next(q for q in queries if q.query_id.endswith(":1"))
    judged = gold_file_qrels(
        (s.file_uuid for s in first.spans), corpus.file_uuid_by_meeting.values()
    )
    assert judged == {"uuid-d1#0": 1}, "a relevance-0 judgement became gold"


def test_an_ungraded_split_is_refused(tmp_path) -> None:
    _write_mrtydi(tmp_path)
    with pytest.raises(ValueError, match="no qrels"):
        ps.load_topics(ps.MRTYDI, tmp_path, "xx", "dev-typo")
    _write_ciral(tmp_path)
    with pytest.raises(ValueError, match="no qrels"):
        ps.load_topics(ps.CIRAL, tmp_path, "hausa", "train")


def test_missing_corpus_is_an_error_not_an_empty_index(tmp_path) -> None:
    _write_ciral(tmp_path)
    (tmp_path / "ciral-corpus" / "passages-v1.0" / "hausa_passages.jsonl").unlink()
    with pytest.raises(FileNotFoundError):
        ps.build_subset(ps.CIRAL, tmp_path, "hausa", query_count=1)


def test_the_registry_builds_all_three_passage_adapters(tmp_path) -> None:
    from app.scripts.corpus_injection.adapters import build_adapter
    from app.scripts.corpus_injection.adapters.passage import PassageCorpusAdapter

    (tmp_path / "multilingual").mkdir()
    _write_mrtydi(tmp_path / "multilingual")
    _write_ciral(tmp_path / "multilingual")
    mrtydi = build_adapter("mrtydi", tmp_path, options={"language": "xx", "query_count": 1})
    ciral = build_adapter("ciral", tmp_path, options={"language": "hausa", "query_count": 1})
    for adapter, key in ((mrtydi, "mrtydi"), (ciral, "ciral")):
        assert isinstance(adapter, PassageCorpusAdapter)
        assert adapter.describe().license_tier == "A"
        assert adapter.meeting_ids() == ["d1#0", "d2#0"]
        doc = adapter.load("d1#0")
        assert (doc.corpus, doc.title, len(doc.turns)) == (key, "Tower", 1)
        assert doc.extra[f"{key}_docid"] == "d1#0"
        assert doc.extra[f"{key}_language"] == adapter.language
