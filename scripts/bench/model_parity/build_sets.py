#!/usr/bin/env python3
"""Build the model parity inputs of docs/results/benchmark-corpus/model_parity_sets.json (plan section 5.2).

    python3 scripts/bench/model_parity/build_sets.py [--set ID ...] [--update-manifest | --check]

Reads whole documents and files from the NAS and the main checkout (read-only, never copied into
git) and writes derived JSON under ``$MODEL_PARITY_WORK/inputs/`` (default
``<main checkout>/.claude/work/model-parity/inputs``). Sets:

- E21 / E21-5: Earnings-21 speaker turns with code-point entity spans (``e21.py``); E21-5 is the
  five transcripts at the 10/30/50/70/90 % quantiles of token count (``select_e21_5``).
- B3: Karpathy full, AMI ES2004a and IS1009a as text turns plus the reference speaker segments the
  gender oracle windows over, with AMI speaker sex.
- CHUNKS, RQ-50, EQ-100: transcript chunks (about 100 words, whole turns), rerank pools of the 40
  best lexical matches per in-house query, and the embedding inputs.
- TOX-1k, TOX-ML, NEMO-500: seeded samples of fetched datasets (need ``pyarrow``, see
  ``requirements-datasets.txt``; fetch with ``scripts/bench/fetch-rag-eval-data.sh --only <key>``).
- CLU: the speaker list of vectors the coordinator generates once for clustering.

``--update-manifest`` rewrites the ``sources`` and ``derived`` fields of the manifest from disk;
``--check`` recomputes them and fails (exit 1) on any difference. Nothing here uses a GPU.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, cast

from defusedxml.ElementTree import parse as parse_xml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import e21
import parity_manifest as manifest_rules
from parity_common import (
    FIXTURES,
    REPO,
    SETS_MANIFEST,
    dump_json,
    inputs_dir,
    load_json,
    main_checkout,
    seeded_sample,
    sha256_file,
)

NAS_E21 = (
    '/mnt/nas/opentranscribe-benchmarks/earnings/'
    'speech-datasets-c05ab6fd8b4b627d123c922a22a39e993dd37635/earnings21'
)
NAS_AMI = '/mnt/nas/datasets/speech/ami'
NAS_AMI_ANNOTATIONS = '/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2'
# The Karpathy fixture lives in the main checkout's git-ignored benchmark/ tree.
KARPATHY_REL = 'backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU'
KARPATHY = main_checkout() / KARPATHY_REL
NAS_PARITY_DATA = '/mnt/nas/opentranscribe-benchmarks/model-parity'
AMI_MEETINGS = ('ES2004a', 'IS1009a')
E21_5_QUANTILES = (0.1, 0.3, 0.5, 0.7, 0.9)
CHUNK_WORDS = 100  # about 128 word pieces: chunks cross the embedders' 128-token window
RERANK_POOL = 40
TOX_ML_LANGUAGES = ('ru', 'es', 'it', 'fr')
TOX_ML_PER_LANGUAGE = 200
TOX_1K = 1000
NEMO_DOCS = 500


def select_e21_5(token_counts: dict[str, int]) -> list[str]:
    """The five transcripts at fixed quantiles of token count (ties broken by file id)."""
    ordered = sorted(token_counts, key=lambda k: (token_counts[k], k))
    return [ordered[round(q * (len(ordered) - 1))] for q in E21_5_QUANTILES]


def e21_ids() -> list[str]:
    """Return the sorted Earnings-21 file ids that have an NLP reference."""
    return sorted(p.stem for p in Path(NAS_E21, 'transcripts', 'nlp_references').glob('*.nlp'))


def build_e21(out: Path) -> None:
    """Write the per-file Earnings-21 turn sets under ``out``."""
    counts: dict[str, int] = {}
    for file_id in e21_ids():
        turns = e21.load_turns(
            Path(NAS_E21, 'transcripts', 'nlp_references', f'{file_id}.nlp'),
            Path(NAS_E21, 'transcripts', 'wer_tags', f'{file_id}.wer_tag.json'),
        )
        counts[file_id] = sum(len(t['text'].split()) for t in turns)
        dump_json(out / 'e21' / f'{file_id}.json', {'file_id': file_id, 'turns': turns})
    dump_json(
        out / 'e21_5.json', {'ids': select_e21_5(counts), 'words': counts, 'rule': 'quantiles'}
    )


def _speaker_runs(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for word in words:
        if not turns or turns[-1]['speaker'] != word['speaker']:
            turns.append(
                {'speaker': word['speaker'], 'start': word['start'], 'end': word['end'], 'w': []}
            )
        turns[-1]['w'].append(word['word'].strip())
        turns[-1]['end'] = word['end']
    return [
        {
            'idx': i,
            'speaker': t['speaker'],
            'start': t['start'],
            'end': t['end'],
            'text': ' '.join(t['w']),
        }
        for i, t in enumerate(turns)
    ]


def read_rttm(path: Path) -> list[dict[str, Any]]:
    """Parse the ``SPEAKER`` lines of an RTTM file into speaker/start/end segments."""
    segments = []
    for line in path.read_text(encoding='utf-8').splitlines():
        f = line.split()
        if f and f[0] == 'SPEAKER':
            segments.append(
                {'speaker': f[7], 'start': float(f[3]), 'end': float(f[3]) + float(f[4])}
            )
    return segments


def ami_sex() -> dict[str, str]:
    """AMI participant id -> ``male``/``female`` (participants.xml ``sex``), ISO-8859-1 NXT XML."""
    root = parse_xml(Path(NAS_AMI_ANNOTATIONS, 'corpusResources', 'participants.xml')).getroot()
    return {
        p.attrib['{http://nite.sourceforge.net/}id']: {'M': 'male', 'F': 'female'}[p.attrib['sex']]
        for p in root.iter('participant')
        if p.attrib.get('sex') in ('M', 'F')
    }


def build_b3(out: Path) -> None:
    """Write the Baseline-3 sets (Karpathy, AMI meetings) with turns and reference RTTM."""
    words = load_json(Path(KARPATHY, 'reference.words.json'))
    dump_json(
        out / 'b3' / 'karpathy.json',
        {
            'name': 'karpathy',
            'turns': _speaker_runs(words),
            'rttm': read_rttm(Path(KARPATHY, 'reference.rttm')),
            'audio': str(Path(KARPATHY, 'audio.wav')),
            'sex': {},
        },
    )
    sex = ami_sex()
    for meeting in AMI_MEETINGS:
        lines = (
            Path(NAS_AMI, 'references', f'{meeting}.txt').read_text(encoding='utf-8').splitlines()
        )
        turns: list[dict[str, Any]] = []
        for line in lines:
            speaker, _, text = line.partition(': ')
            turns.append({'idx': len(turns), 'speaker': speaker, 'text': text})
        rttm = read_rttm(Path(NAS_AMI, 'references', f'{meeting}.rttm'))
        dump_json(
            out / 'b3' / f'{meeting}.json',
            {
                'name': meeting,
                'turns': turns,
                'rttm': rttm,
                'audio': str(Path(NAS_AMI, 'audio', f'{meeting}.Mix-Headset.wav')),
                'sex': {s: sex[s] for s in sorted({r['speaker'] for r in rttm}) if s in sex},
            },
        )


def chunk_turns(doc: str, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cut turns into chunks of 100 to 199 words.

    Turns longer than 100 words are cut at word boundaries first, then pieces are joined
    (newline) until a chunk holds at least ``CHUNK_WORDS`` words.
    """
    pieces: list[str] = []
    for turn in turns:
        words = turn['text'].split()
        pieces += [' '.join(words[i : i + CHUNK_WORDS]) for i in range(0, len(words), CHUNK_WORDS)]
    chunks, parts, count = [], [], 0
    for piece in pieces:
        parts.append(piece)
        count += len(piece.split())
        if count >= CHUNK_WORDS:
            chunks.append(parts)
            parts, count = [], 0
    if parts:
        chunks.append(parts)
    return [{'id': f'{doc}#{i}', 'doc': doc, 'text': '\n'.join(p)} for i, p in enumerate(chunks)]


def build_chunks(out: Path) -> None:
    """Write ``chunks.json``, the word chunks cut from the Earnings-21 and Baseline-3 turns."""
    chunks = []
    for file_id in load_json(out / 'e21_5.json')['ids']:
        turns = load_json(out / 'e21' / f'{file_id}.json')['turns']
        chunks += chunk_turns(f'e21-{file_id}', turns)
    for name in ('karpathy', *AMI_MEETINGS):
        chunks += chunk_turns(f'b3-{name}', load_json(out / 'b3' / f'{name}.json')['turns'])
    dump_json(out / 'chunks.json', {'chunk_words': CHUNK_WORDS, 'chunks': chunks})


_WORD = re.compile(r'[a-z0-9]+')


def _bag(text: str) -> Counter[str]:
    return Counter(_WORD.findall(text.lower()))


def build_rerank(out: Path) -> None:
    """Write the rerank candidate pools: each query with its lexically scored chunk candidates."""
    chunks = load_json(out / 'chunks.json')['chunks']
    bags = [_bag(c['text']) for c in chunks]
    document_frequency: Counter[str] = Counter(w for b in bags for w in b)
    n = len(chunks)
    queries = load_json(FIXTURES / 'rerank_queries.json')['queries']
    pools = []
    for query in queries:
        terms = {w for w in _bag(query) if w in document_frequency}
        score = [
            sum(b[w] / (1 + b[w]) * (n / document_frequency[w]) ** 0.5 for w in terms) for b in bags
        ]
        order = sorted(range(n), key=lambda i: (-score[i], i))[:RERANK_POOL]
        pools.append(
            {
                'query': query,
                'passages': [{'id': chunks[i]['id'], 'text': chunks[i]['text']} for i in order],
            }
        )
    dump_json(out / 'rerank_pools.json', {'pool': RERANK_POOL, 'pools': pools})


def build_embed(out: Path) -> None:
    """Write ``embed_inputs.json`` from the embedding parity probe texts."""
    probe = load_json(
        Path(__file__).resolve().parents[3] / 'backend/app/services/embeddings/parity_probe.json'
    )['texts']
    dump_json(
        out / 'embed_inputs.json',
        {
            'probe': probe,
            'chunks': load_json(out / 'chunks.json')['chunks'],
            'queries': load_json(FIXTURES / 'embed_queries.json')['queries'],
        },
    )


def _table(path: Path, columns: list[str]) -> list[dict[str, Any]]:
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise SystemExit(
            'pyarrow is needed to read the parquet datasets: '
            'uv venv + uv pip install -r scripts/bench/model_parity/requirements-datasets.txt'
        ) from exc
    return cast(list[dict[str, Any]], pq.read_table(path, columns=columns).to_pylist())


def build_tox1k(out: Path) -> None:
    """Write the seeded 1,000-comment English toxicity sample."""
    rows = _table(
        Path(NAS_PARITY_DATA, 'civil-comments/data/test-00000-of-00001.parquet'),
        ['text', 'toxicity'],
    )
    rows = [r for r in rows if r['text'] and r['text'].strip()]
    picked = seeded_sample(rows, TOX_1K, 'tox1k')
    dump_json(
        out / 'tox1k.json', {'texts': [{'text': r['text'], 'label': r['toxicity']} for r in picked]}
    )


def build_tox_ml(out: Path) -> None:
    """Write the seeded multilingual toxicity samples, one per language."""
    data: dict[str, Any] = {}
    for lang in TOX_ML_LANGUAGES:
        rows = _table(
            Path(NAS_PARITY_DATA, f'textdetox/data/{lang}-00000-of-00001.parquet'),
            ['text', 'toxic'],
        )
        rows = [r for r in rows if r['text'] and r['text'].strip()]
        half = TOX_ML_PER_LANGUAGE // 2
        picked = seeded_sample([r for r in rows if r['toxic'] == 1], half, f'toxml-{lang}-1')
        picked += seeded_sample([r for r in rows if r['toxic'] == 0], half, f'toxml-{lang}-0')
        data[lang] = [{'text': r['text'], 'label': r['toxic']} for r in picked]
    fixtures = load_json(FIXTURES / 'toxicity_pt_tr.json')
    data.update({lang: fixtures[lang] for lang in ('pt', 'tr')})
    dump_json(out / 'tox_ml.json', {'tier': 'B', 'languages': data})


def build_nemo(out: Path) -> None:
    """Write the seeded Nemotron-PII documents with their parsed span lists."""
    rows = _table(
        Path(NAS_PARITY_DATA, 'nemotron-pii/data/test-00000-of-00001.parquet'),
        ['uid', 'text', 'spans'],
    )
    picked = seeded_sample(rows, NEMO_DOCS, 'nemo500')
    for row in picked:  # the parquet column holds the span list as a Python literal string
        if isinstance(row['spans'], str):
            row['spans'] = ast.literal_eval(row['spans'])
    dump_json(out / 'nemo500.json', {'documents': picked})


def build_clu(out: Path) -> None:
    """The recordings whose speakers the coordinator embeds once: B3 plus the AMI test split."""
    test16 = load_json(
        Path(__file__).resolve().parents[3] / 'docs/results/benchmark-corpus/parity_ami_test16.json'
    )
    meetings = [
        {
            'name': e['recording_id'],
            'audio': e['filename'],
            'rttm': f'{NAS_AMI}/references/{e["recording_id"]}.rttm',
        }
        for e in test16['files']
    ]
    b3 = [
        {'name': n, 'audio': load_json(out / 'b3' / f'{n}.json')['audio'], 'rttm': None}
        for n in ('karpathy', *AMI_MEETINGS)
    ]
    dump_json(
        out / 'clu_spec.json',
        {
            'recordings': b3 + meetings,
            'note': 'vectors are generated once by the coordinator, outside git',
        },
    )


BUILDERS: dict[str, Any] = {
    'E21': build_e21,
    'B3': build_b3,
    'CHUNKS': build_chunks,
    'RQ-50': build_rerank,
    'EQ-100': build_embed,
    'TOX-1k': build_tox1k,
    'TOX-ML': build_tox_ml,
    'NEMO-500': build_nemo,
    'CLU': build_clu,
}
# Builders read earlier builders' outputs, so the order is fixed.
ORDER = ['E21', 'B3', 'CHUNKS', 'RQ-50', 'EQ-100', 'TOX-1k', 'TOX-ML', 'NEMO-500', 'CLU']
# What each manifest set id is derived from. E21-5 is a choice inside E21's build.
OUTPUTS: dict[str, list[str]] = {
    'E21': ['e21/*.json'],
    'E21-5': ['e21_5.json'],
    'B3': ['b3/*.json'],
    'RQ-50': ['chunks.json', 'rerank_pools.json'],
    'EQ-100': ['embed_inputs.json'],
    'TOX-1k': ['tox1k.json'],
    'TOX-ML': ['tox_ml.json'],
    'NEMO-500': ['nemo500.json'],
    'CLU': ['clu_spec.json'],
}


def manifest_digest(directory: Path, patterns: list[str]) -> dict[str, Any]:
    """Count and combined sha256 of the files a set derived (name and content, sorted)."""
    files = sorted({p for pat in patterns for p in directory.glob(pat)})
    digest = hashlib.sha256()
    for p in files:
        digest.update(f'{p.relative_to(directory).as_posix()} {sha256_file(p)}\n'.encode())
    return {'files': len(files), 'sha256': digest.hexdigest()}


def _glob_path(pattern: str) -> list[Path]:
    """Expand a glob that may be absolute (``Path.glob`` refuses those, so split the anchor)."""
    anchor = Path(pattern).anchor
    return list(Path(anchor or '.').glob(pattern[len(anchor) :]))


def source_entries(entry: dict[str, Any]) -> list[dict[str, str]]:
    """Sources of a set: main-checkout files and repo files as relative paths, others absolute."""
    root = main_checkout()
    checkout = [
        str(p.relative_to(root))
        for pattern in entry.get('checkout_globs', [])
        for p in sorted(root.glob(pattern))
    ]
    absolute = [
        str(p) for pattern in entry.get('source_globs', []) for p in sorted(_glob_path(pattern))
    ]
    relative = [
        str(p.relative_to(REPO))
        for pattern in entry.get('repo_globs', [])
        for p in sorted(REPO.glob(pattern))
    ]

    def where(p: str) -> Path:
        if p in checkout:
            return cast(Path, root / p)
        return REPO / p if p in relative else Path(p)

    return [{'path': p, 'sha256': sha256_file(where(p))} for p in [*checkout, *absolute, *relative]]


def compute(sets: list[dict[str, Any]], out: Path) -> dict[str, dict[str, Any]]:
    """Compute the sources and derived-output digests of each set entry, keyed by set id."""
    result: dict[str, dict[str, Any]] = {}
    for entry in sets:
        found: dict[str, Any] = {'sources': source_entries(entry)}
        derived = manifest_digest(out, OUTPUTS.get(entry['id'], []))
        if derived['files']:
            found['derived'] = derived
        result[entry['id']] = found
    return result


def main() -> int:
    """Build the parity input sets, or check or update their manifest; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument(
        '--set', action='append', choices=ORDER, help='build only these (default all)'
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        '--update-manifest', action='store_true', help='write sources/derived from disk'
    )
    mode.add_argument(
        '--check', action='store_true', help='fail when disk differs from the manifest'
    )
    args = parser.parse_args()

    out = inputs_dir()
    manifest = load_json(SETS_MANIFEST)
    if not args.check and not args.update_manifest:
        for set_id in ORDER:
            if not args.set or set_id in args.set:
                print(f'building {set_id} -> {out}')
                BUILDERS[set_id](out)
    found = compute(manifest['sets'], out)
    if args.update_manifest:
        for entry in manifest['sets']:
            entry.update(found[entry['id']])
        dump_json(SETS_MANIFEST, manifest)
        print(f'updated {SETS_MANIFEST}')
        return 0
    if args.check:
        bad = [
            f'{e["id"]}: {key} differs'
            for e in manifest['sets']
            for key in ('sources', 'derived')
            if e.get(key, [] if key == 'sources' else None)
            != found[e['id']].get(key, [] if key == 'sources' else None)
        ]
        bad += manifest_rules.validate(manifest)
        print('\n'.join(bad) or 'manifest matches disk and is well formed')
        return 1 if bad else 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
