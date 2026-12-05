"""Adapter registry — one entry per injectable eval corpus.

Adding a corpus means writing a :class:`~.base.CorpusAdapter` subclass and one
line here. The injection core, the manifest and the CLI are corpus-agnostic and
do not change.

``options`` carries per-corpus knobs from the CLI (the synthetic tier's meeting
budget, say). It is a dict rather than extra parameters so a new knob does not
change every builder's signature.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.scripts.corpus_injection.adapters.ami import AMIDistractorAdapter
from app.scripts.corpus_injection.adapters.base import CorpusAdapter
from app.scripts.corpus_injection.adapters.ciral import CiralAdapter
from app.scripts.corpus_injection.adapters.elitr_bench import ElitrBenchAdapter
from app.scripts.corpus_injection.adapters.miracl import DEFAULT_QUERY_COUNT
from app.scripts.corpus_injection.adapters.miracl import MiraclAdapter
from app.scripts.corpus_injection.adapters.mrtydi import MrTydiAdapter
from app.scripts.corpus_injection.adapters.qmsum import QMSumAdapter
from app.scripts.corpus_injection.adapters.synthetic import DEFAULT_MEETING_BUDGET
from app.scripts.corpus_injection.adapters.synthetic import DEFAULT_SELECT_FOR
from app.scripts.corpus_injection.adapters.synthetic import SyntheticAdapter

Builder = Callable[[Path, Path, dict[str, Any]], CorpusAdapter]

# Default sub-directory of $RAG_EVAL_DATA_DIR each corpus lives in, and how to
# build its adapter. Timed-reference roots are wired here rather than inside the
# adapter so the CLI can point at a relocated copy.
_BUILDERS: dict[str, tuple[str, Builder]] = {
    "qmsum": (
        "qmsum",
        lambda root, data_dir, _options: QMSumAdapter(
            root, ami_root=data_dir / "ami", icsi_root=data_dir / "icsi"
        ),
    ),
    # Distractor-only: 34 AMI meetings QMSum's Product domain does not already
    # redistribute (issue #461 A5). Ships no query loader in harness/corpora.py on
    # purpose — it enlarges the retrieval haystack for QMSum's own gold queries, it
    # does not add judgements of its own. See adapters/ami.py's module docstring.
    "ami": (
        "ami",
        lambda root, data_dir, _options: AMIDistractorAdapter(root, qmsum_root=data_dir / "qmsum"),
    ),
    # MIRACL lives one level down from $RAG_EVAL_DATA_DIR: the topics/qrels and the
    # passage shards are sibling directories under `multilingual/`, so the adapter
    # root is that parent rather than either of them.
    "miracl": (
        "multilingual",
        lambda root, _data_dir, options: MiraclAdapter(
            root,
            language=str(options.get("language", "es")),
            query_count=int(options.get("query_count", DEFAULT_QUERY_COUNT)),
            split=str(options.get("split", "dev")),
        ),
    ),
    # Mr. TyDi and CIRAL: same one-passage-per-file shape as MIRACL. The adapter root is
    # the NAS `multilingual/` parent holding `mrtydi/` + `mrtydi-corpus/` (resp. `ciral/` + `ciral-corpus/`).
    "mrtydi": (
        "multilingual",
        lambda root, _data_dir, options: MrTydiAdapter(
            root,
            language=str(options.get("language", "arabic")),
            query_count=int(options.get("query_count", DEFAULT_QUERY_COUNT)),
            split=str(options.get("split", "dev")),
        ),
    ),
    "ciral": (
        "multilingual",
        lambda root, _data_dir, options: CiralAdapter(
            root,
            language=str(options.get("language", "hausa")),
            query_count=int(options.get("query_count", DEFAULT_QUERY_COUNT)),
            split=str(options.get("split", "dev")),
        ),
    ),
    # 18 noisy ASR meeting transcripts + 271 human QA pairs incl. a dedicated "who"
    # category (#521). Tier B via the TRANSCRIPTS (ELITR-minuting, CC BY-NC-SA); the
    # QA layer itself is CC-BY-4.0 — see adapters/elitr_bench.py's module docstring.
    "elitr-bench": (
        "elitr-bench",
        lambda root, _data_dir, _options: ElitrBenchAdapter(root),
    ),
    "synthetic": (
        "synthetic",
        lambda root, _data_dir, options: SyntheticAdapter(
            root,
            meetings=int(options.get("meetings", DEFAULT_MEETING_BUDGET)),
            select_for=tuple(options.get("select_for") or DEFAULT_SELECT_FOR),
        ),
    ),
}

AVAILABLE = tuple(sorted(_BUILDERS))


def build_adapter(
    key: str,
    data_dir: Path,
    root: Path | None = None,
    options: dict[str, Any] | None = None,
) -> CorpusAdapter:
    """Instantiate the adapter for ``key``.

    Args:
        key: Corpus key, one of :data:`AVAILABLE`.
        data_dir: ``$RAG_EVAL_DATA_DIR`` — the parent holding every corpus.
        root: Override for this corpus's own directory.
        options: Per-corpus knobs; unknown keys are ignored by every builder.

    Raises:
        KeyError: Unknown corpus key.
        FileNotFoundError: The resolved root does not exist.
    """
    if key not in _BUILDERS:
        raise KeyError(f"Unknown corpus '{key}'. Available: {', '.join(AVAILABLE)}")
    subdir, builder = _BUILDERS[key]
    resolved = Path(root) if root else Path(data_dir) / subdir
    if not resolved.is_dir():
        raise FileNotFoundError(f"Corpus '{key}' not found at {resolved}")
    return builder(resolved, Path(data_dir), options or {})


__all__ = [
    "AVAILABLE",
    "AMIDistractorAdapter",
    "CiralAdapter",
    "CorpusAdapter",
    "ElitrBenchAdapter",
    "MrTydiAdapter",
    "QMSumAdapter",
    "SyntheticAdapter",
    "build_adapter",
]
