"""Passage-retrieval corpora as (topics, qrels, bounded passage subset) (#453, #1076 SQ-E).

MIRACL, Mr. TyDi and CIRAL are all "a question, judged passages" collections: topics are
``qid <TAB> text``, qrels are the TREC 4-column form, and the passages are JSONL rows
``{"docid", "title", "text"}``. They differ only in where those files sit, so one
:class:`Layout` per corpus carries the paths and every reader below is shared.

Rules that hold for every layout (each was learned on MIRACL):

* **Score only splits that ship qrels.** A run over ungraded topics ranks fine and cannot
  be graded, and it reports success.
* **Negatives stay in the subset.** A subset of positives alone makes every retriever
  look perfect, because there is nothing else to rank.
* **Never expand a corpus wholesale.** The corpus is streamed once and only the judged
  docids are kept; the subset is cached because the scan costs the same for 20 docids as
  for 2000.
* All three are Apache-2.0 judgements (Tier A in the NAS ``MANIFEST.tsv``) over
  CC BY-SA or news text; the adapters' ``describe()`` states the tier.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Passage:
    """One judged passage; ``docid`` is the corpus's own identifier."""

    docid: str
    title: str
    text: str


@dataclass(frozen=True)
class Layout:
    """Where one corpus keeps its topics, qrels and passage shards."""

    name: str
    scoreable_splits: tuple[str, ...]
    topics_path: Callable[[Path, str, str], Path]
    qrels_path: Callable[[Path, str, str], Path]
    shard_paths: Callable[[Path, str], list[Path]]


def load_topics(layout: Layout, root: Path, language: str, split: str = "dev") -> dict[str, str]:
    """``qid -> query text``.

    Raises:
        ValueError: the split ships no qrels, or the file parses to nothing.
        FileNotFoundError: the topics file is absent.
    """
    if split not in layout.scoreable_splits:
        raise ValueError(
            f"{layout.name} split {split!r} ships no qrels, so a run over it cannot be "
            f"scored (and would report success anyway). Scoreable splits: "
            f"{layout.scoreable_splits}"
        )
    path = layout.topics_path(root, language, split)
    topics: dict[str, str] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            qid, _, text = line.rstrip("\n").partition("\t")
            if qid and text:
                topics[qid] = text
    if not topics:
        raise ValueError(f"{path} parsed to zero topics — check the format has not changed")
    return topics


def load_qrels(
    layout: Layout, root: Path, language: str, split: str = "dev"
) -> dict[str, dict[str, int]]:
    """``qid -> {docid: grade}`` from the TREC 4-column form; grades are kept graded."""
    path = layout.qrels_path(root, language, split)
    qrels: dict[str, dict[str, int]] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 4:
                qid, _, docid, grade = parts
                qrels.setdefault(qid, {})[docid] = int(grade)
    if not qrels:
        raise ValueError(f"{path} parsed to zero judgements — check the format has not changed")
    return qrels


def judged_docids(qrels: dict[str, dict[str, int]], qids: list[str]) -> set[str]:
    """Every docid judged for ``qids``, relevant or not (negatives are the distractors)."""
    wanted: set[str] = set()
    for qid in qids:
        wanted.update(qrels.get(qid, {}))
    return wanted


def _open_lines(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open(encoding="utf-8")


def extract_passages(
    layout: Layout, root: Path, language: str, docids: set[str], *, progress_every: int = 0
) -> dict[str, Passage]:
    """Stream the shards ONCE, keeping only ``docids``; stops when all are found."""
    shards = layout.shard_paths(root, language)
    if not shards:
        raise FileNotFoundError(f"no passage shards for {layout.name}/{language} under {root}")
    found: dict[str, Passage] = {}
    remaining = set(docids)
    scanned = 0
    for shard in shards:
        if not remaining:
            break
        with _open_lines(shard) as handle:
            for line in handle:
                scanned += 1
                if progress_every and scanned % progress_every == 0:
                    print(f"  scanned {scanned:,} passages, {len(remaining):,} still wanted")
                if not remaining:
                    break
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                docid = row.get("docid")
                if docid in remaining:
                    remaining.discard(docid)
                    found[docid] = Passage(docid, row.get("title", ""), row.get("text", ""))
    return found


def build_subset(
    layout: Layout,
    root: Path,
    language: str,
    *,
    query_count: int,
    split: str = "dev",
    cache_dir: Path | None = None,
    rebuild: bool = False,
) -> tuple[dict[str, str], dict[str, dict[str, int]], dict[str, Passage]]:
    """Topics, qrels and passages for the first ``query_count`` queries (sorted qid order).

    Sorted, not sampled: two runs must score the identical subset. The passage subset is
    cached; a cache that does not cover the request is ignored, never scored against.
    """
    topics = load_topics(layout, root, language, split)
    qrels = load_qrels(layout, root, language, split)
    qids = sorted(topics)[:query_count]
    topics = {qid: topics[qid] for qid in qids}
    qrels = {qid: qrels[qid] for qid in qids if qid in qrels}
    wanted = judged_docids(qrels, qids)

    cache = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache = cache_dir / f"{layout.name}-{language}-{split}-{query_count}.jsonl"
    if cache is not None and cache.exists() and not rebuild:
        cached = {}
        with cache.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                cached[row["docid"]] = Passage(**row)
        if wanted.issubset(cached):
            return topics, qrels, {d: cached[d] for d in wanted}

    passages = extract_passages(layout, root, language, wanted)
    missing = wanted - set(passages)
    if missing:
        # Visible, not fatal: a judged passage absent from the corpus caps recall for a
        # reason unrelated to the retriever under test.
        print(
            f"  WARNING: {len(missing)} of {len(wanted)} judged passages are absent from "
            f"the {language} corpus; recall is capped below 1.0 for reasons unrelated to "
            "retrieval quality"
        )
    if cache is not None:
        with cache.open("w", encoding="utf-8") as handle:
            for passage in passages.values():
                row = {"docid": passage.docid, "title": passage.title, "text": passage.text}
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return topics, qrels, passages


def _flat_layout_paths(
    group: str, version: str
) -> tuple[Callable[[Path, str, str], Path], Callable[[Path, str, str], Path]]:
    def topics(root: Path, language: str, split: str) -> Path:
        base = root / group / f"{group}-{version}-{language}"
        return base / "topics" / f"topics.{group}-{version}-{language}-{split}.tsv"

    def qrels(root: Path, language: str, split: str) -> Path:
        base = root / group / f"{group}-{version}-{language}"
        return base / "qrels" / f"qrels.{group}-{version}-{language}-{split}.tsv"

    return topics, qrels


_MIRACL_TOPICS, _MIRACL_QRELS = _flat_layout_paths("miracl", "v1.0")

#: The 18 languages MIRACL v1.0 publishes.
MIRACL_LANGUAGES = (
    "ar",
    "bn",
    "de",
    "en",
    "es",
    "fa",
    "fi",
    "fr",
    "hi",
    "id",
    "ja",
    "ko",
    "ru",
    "sw",
    "te",
    "th",
    "yo",
    "zh",
)

MIRACL = Layout(
    name="miracl",
    scoreable_splits=("dev", "train"),
    topics_path=_MIRACL_TOPICS,
    qrels_path=_MIRACL_QRELS,
    shard_paths=lambda root, language: sorted(
        (root / "miracl-corpus" / f"miracl-corpus-v1.0-{language}").glob("*.jsonl.gz")
    ),
)

#: Mr. TyDi languages are spelled out (``arabic``), matching the NAS directory names.
MRTYDI_LANGUAGES = (
    "arabic",
    "bengali",
    "english",
    "finnish",
    "indonesian",
    "japanese",
    "korean",
    "russian",
    "swahili",
    "telugu",
    "thai",
)

MRTYDI = Layout(
    name="mrtydi",
    scoreable_splits=("dev", "test", "train"),
    topics_path=lambda root, language, split: (
        root / "mrtydi" / f"mrtydi-v1.1-{language}" / "ir-format-data" / f"topics.{split}.txt"
    ),
    qrels_path=lambda root, language, split: (
        root / "mrtydi" / f"mrtydi-v1.1-{language}" / "ir-format-data" / f"qrels.{split}.txt"
    ),
    shard_paths=lambda root, language: [
        path
        for path in [root / "mrtydi-corpus" / f"mrtydi-v1.1-{language}" / "corpus.jsonl.gz"]
        if path.is_file()
    ],
)

#: CIRAL's directory uses the language name, its file names the ISO code.
CIRAL_CODES = {"hausa": "ha", "somali": "so", "swahili": "sw", "yoruba": "yo"}


def _ciral_path(kind: str, root: Path, language: str, split: str) -> Path:
    folder = "topics" if kind == "topics" else "qrels"
    name = f"{kind}.ciral-v1.0-{CIRAL_CODES[language]}-{split}.tsv"
    return root / "ciral" / f"ciral-{language}" / folder / name


CIRAL = Layout(
    name="ciral",
    scoreable_splits=("dev", "test-a", "test-b"),
    topics_path=lambda root, language, split: _ciral_path("topics", root, language, split),
    qrels_path=lambda root, language, split: _ciral_path("qrels", root, language, split),
    shard_paths=lambda root, language: [
        path
        for path in [root / "ciral-corpus" / "passages-v1.0" / f"{language}_passages.jsonl"]
        if path.is_file()
    ],
)
