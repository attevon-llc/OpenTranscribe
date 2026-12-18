#!/usr/bin/env python3
"""Back up the engine's model cache to a catalog folder, one model card per set.

Copies every verified model set directory of the engine cache (default
``<repo>/models/engine``) to ``<dest>/<set>/<revision>/`` with rsync, then checks each
copied file's sha256 against ``engine/models/manifest.toml`` (or, for files the manifest
does not list such as the converted Whisper exports, against the source's own hash) and
exits non-zero on any mismatch. It writes ``<dest>/<set>/MODEL_CARD.md`` per set and a
top-level ``<dest>/README.md`` table.

Safe to re-run: rsync only transfers files whose size or mtime differ, nothing is ever
deleted on the destination, and precision exports added later (for example a Whisper
``<revision>-i8`` directory) are picked up as new revisions of their set. Secrets are never
copied: files named ``token``/``stored_tokens``/``.env*``/``*.key``/``*.pem`` are excluded,
and ``models/huggingface`` (token files) is never read because only ``models/engine`` is
walked. ``licences/`` (acceptance records name a user and host) and the CUDA/tune caches
are not model sets and are skipped.

Examples:
    scripts/ops/models-backup.py --dest /mnt/nas/ai/models/opentranscribe --dry-run
    scripts/ops/models-backup.py --dest /mnt/nas/ai/models/opentranscribe
    scripts/ops/models-backup.py --dest DIR --sets whisper-tiny-native,parakeet-tdt-0_6b-v2
"""

from __future__ import annotations

import argparse
import concurrent.futures
import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SECRET_PATTERNS = (
    'token',
    'stored_tokens',
    '.env*',
    '*.key',
    '*.pem',
    '*.p12',
    '*.pfx',
    'id_rsa*',
    'id_ed25519*',
)
LICENCE_FILE = re.compile(r'^(LICEN[SC]E|NOTICE|COPYING)', re.I)
EXPORT_SUFFIX = '-engine-export'

# (name regex) -> (family, task, what OpenTranscribe uses it for); first match wins.
META: list[tuple[str, tuple[str, str, str]]] = [
    (
        r'^whisper-.*(-native|-engine-export)$',
        (
            'Whisper',
            'speech recognition',
            'batch transcription on the Rust engine (selectable per file)',
        ),
    ),
    (
        r'^parakeet',
        (
            'NVIDIA Parakeet TDT',
            'speech recognition',
            'fast batch/live transcription on the Rust engine',
        ),
    ),
    (
        r'^nemotron',
        ('NVIDIA Nemotron streaming ASR', 'streaming speech recognition', 'live captions'),
    ),
    (
        r'^diar$',
        (
            'speakrs (pyannote-derived)',
            'speaker diarization',
            'who-spoke-when and speaker embeddings',
        ),
    ),
    (r'^align', ('wav2vec2', 'forced alignment', 'word-level timestamps')),
    (r'^gender', ('wav2vec2', 'speaker gender classification', 'speaker profile attribute')),
    (r'^gliner', ('GLiNER', 'PII entity detection', 'content redaction')),
    (r'^toxicity', ('BERT/XLM-R', 'toxicity classification', 'content redaction')),
    (r'^rerank', ('cross-encoder', 'passage reranking', 'RAG chat retrieval')),
    (r'^embed', ('sentence-transformers MiniLM', 'text embeddings', 'search and RAG retrieval')),
    (r'^vad$', ('Silero VAD', 'voice activity detection', 'speech segmentation')),
    (r'^spacy', ('spaCy en_core_web_sm', 'NLP pipeline', 'sentence/keyphrase processing')),
    (r'^punkt', ('NLTK punkt_tab', 'sentence tokenization', 'transcript chunking')),
]


@dataclass
class Rev:
    """One revision directory of a set in the cache."""

    revision: str
    src: Path
    files: list[str] = field(default_factory=list)  # relative posix paths


@dataclass
class Unit:
    """A backed-up set: its manifest set, kind and revision directories."""

    name: str
    kind: str  # "hub" (as downloaded) or "export" (converted by ot-engine)
    manifest_set: str
    revs: list[Rev] = field(default_factory=list)


def is_secret(name: str) -> bool:
    """True when a file name must never be copied."""
    return any(fnmatch.fnmatch(name, p) for p in SECRET_PATTERNS)


def list_files(root: Path) -> list[str]:
    """Relative posix paths of every non-secret file under root."""
    out = []
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if p.is_file() and not any(is_secret(part) for part in rel.parts):
            out.append(rel.as_posix())
    return out


def discover(cache: Path, manifest: dict) -> list[Unit]:
    """Units present in the cache: manifest hub sets, then converted Whisper exports."""
    units = []
    for sname, s in manifest['sets'].items():
        src = cache / s['dir'] / s['revision']
        if src.is_dir():
            units.append(Unit(sname, 'hub', sname, [Rev(s['revision'], src, list_files(src))]))
    native = cache / 'whisper-native'
    for model in sorted(native.iterdir()) if native.is_dir() else []:
        revs = [Rev(r.name, r, list_files(r)) for r in sorted(model.iterdir()) if r.is_dir()]
        if revs:
            units.append(Unit(model.name + EXPORT_SUFFIX, 'export', model.name + '-native', revs))
    return units


def select(units: list[Unit], sets: str) -> list[Unit]:
    """Units named by --sets ('all' keeps every unit); unknown names abort."""
    if sets == 'all':
        return units
    wanted = [s for s in sets.split(',') if s]
    known = {u.name for u in units}
    missing = [w for w in wanted if w not in known]
    if missing:
        raise SystemExit(f'unknown or absent sets: {", ".join(missing)}')
    return [u for u in units if u.name in wanted]


def expected_hashes(manifest: dict, set_name: str) -> dict[str, str]:
    """Manifest sha256 by file name for a set (source and converted files)."""
    s = manifest['sets'].get(set_name, {})
    return {
        f['name']: f['sha256']
        for f in s.get('files', []) + s.get('converted', [])
        if f.get('sha256')
    }


def sha256(path: Path) -> str:
    """Hex sha256 of a file, read in 8 MiB chunks."""
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def sync(src: Path, dst: Path, dry_run: bool) -> list[str]:
    """The rsync command line for one revision (incremental, no deletion)."""
    cmd = [
        'nice',
        '-n',
        '19',
        'ionice',
        '-c3',
        'rsync',
        '-rt',
        '--partial',
        '--no-perms',
        '--no-owner',
        '--no-group',
    ]
    cmd += [f'--exclude={p}' for p in SECRET_PATTERNS]
    if dry_run:
        cmd.append('--dry-run')
    return cmd + [f'{src}/', f'{dst}/']


def verify_rev(rev: Rev, dst: Path, expected: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """sha256 of every copied file, and the list of mismatches (against the manifest, else the source)."""
    errors: list[str] = []

    def one(rel: str) -> tuple[str, str]:
        got = sha256(dst / rel) if (dst / rel).is_file() else 'MISSING'
        want = expected.get(rel) or sha256(rev.src / rel)
        if got != want:
            errors.append(f'{rev.revision}/{rel}: expected {want[:12]} got {got[:12]}')
        return rel, want

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return dict(pool.map(one, rev.files)), errors


def safetensors_dtype(path: Path) -> str:
    """Dominant tensor dtypes from a safetensors header, or 'unknown'."""
    with path.open('rb') as fh:
        n = int.from_bytes(fh.read(8), 'little')
        if not 0 < n < (1 << 27):
            return 'unknown'
        try:
            hdr = json.loads(fh.read(n))
        except ValueError:
            return 'unknown'
    counts: dict[str, int] = {}
    for k, v in hdr.items():
        if k != '__metadata__':
            counts[v['dtype']] = counts.get(v['dtype'], 0) + 1
    return '/'.join(sorted(counts, key=counts.__getitem__, reverse=True)) or 'unknown'


def precision(rev: Rev) -> str:
    """Precision label of a revision: export manifest dtype or safetensors header."""
    man = rev.src / 'manifest.json'
    if man.is_file():
        return str(json.loads(man.read_text()).get('dtype', 'unknown')).upper()
    for w in ('model.safetensors', 'weights.safetensors'):
        if (rev.src / w).is_file():
            return safetensors_dtype(rev.src / w).upper()
    return 'as published (not a safetensors set)'


def find_results(docs: Path | None, aliases: list[str], limit: int = 5) -> list[str]:
    """Table rows of benchmark docs that name the model and carry a number."""
    if not docs or not docs.is_dir():
        return []
    pats = [re.compile(r'(?<![\w.-])' + re.escape(a) + r'(?![\w.-])', re.I) for a in aliases]
    rows = []
    for md in sorted(docs.rglob('*.md')):
        for line in md.read_text(errors='replace').splitlines():
            if (
                line.startswith('|')
                and re.search(r'\d', line)
                and any(p.search(line) for p in pats)
            ):
                rows.append(f'`{md.relative_to(docs.parent)}`: {line.strip()}')
                if len(rows) >= limit:
                    return rows
    return rows


def meta_for(name: str) -> tuple[str, str, str]:
    """(family, task, use) for a set name."""
    for pat, m in META:
        if re.search(pat, name):
            return m
    return (name, 'model', 'OpenTranscribe engine')


def licence_block(sset: dict, rev: Rev, hashes: dict[str, str]) -> list[str]:
    """Licence lines of a card: SPDX id, acceptance terms, carried licence files."""
    lines = [f'- SPDX / id: `{sset.get("license", "unknown")}`']
    acc = sset.get('acceptance')
    if acc:
        lines.append(
            f'- Published under its own terms: `{acc["licence_id"]}` ({acc["url"]}). The operator must accept them before use '
            f'(`ot-engine models pull --accept-licence`). The governing text is `{acc["file"]}`, copied with this set '
            f'(sha256 `{hashes.get(acc["file"], "n/a")}`).'
        )
    carried = [f for f in rev.files if LICENCE_FILE.match(Path(f).name)]
    if carried:
        lines.append(
            '- Licence/notice files carried in this set: ' + ', '.join(f'`{f}`' for f in carried)
        )
    return lines


def render_card(
    unit: Unit,
    sset: dict,
    revs: list[tuple[Rev, dict[str, str], str]],
    *,
    commit: str,
    version: str,
    results: list[str],
) -> str:
    """The MODEL_CARD.md text for one set."""
    family, task, use = meta_for(unit.name)
    src = sset.get('repository', 'unknown')
    out = [
        f'# {unit.name}',
        '',
        f'**Model:** {family}  ',
        f'**Task:** {task}  ',
        f'**Used by OpenTranscribe for:** {use}  ',
        f'**Kind:** {"converted by ot-engine" if unit.kind == "export" else "as downloaded from the source"}',
        '',
        '## Source',
        '',
        f'- Repository: `{src}`'
        + ('' if sset.get('source') != 'url' else ' (pinned release assets, not the Hub)'),
        f'- Revision: `{sset.get("revision", "n/a")}`',
        f'- Pinned in `engine/models/manifest.toml` as set `{unit.manifest_set}`',
        '',
        '## Licence',
        '',
    ]
    out += licence_block(sset, revs[0][0], revs[0][1])
    out += ['', '## Precision and revisions', '']
    out += ['| revision dir | precision | files | size |', '|---|---|---|---|']
    for rev, _hashes, prec in revs:
        size = sum((rev.src / f).stat().st_size for f in rev.files)
        out.append(f'| `{rev.revision}` | {prec} | {len(rev.files)} | {size / 1e9:.2f} GB |')
    out += ['', '## How it was made', '']
    if unit.kind == 'export':
        for rev, _, prec in revs:
            dt = ' --dtype i8' if rev.revision.endswith('-i8') else ''
            out.append(
                f'- `{rev.revision}` ({prec}): `ot-engine models export-whisper --model {unit.name.removesuffix(EXPORT_SUFFIX)}{dt}`'
            )
        out.append(
            f'- Engine version {version}, repository commit `{commit}`; input is the pinned source set `{unit.manifest_set}`.'
        )
    else:
        conv = sset.get('converted', [])
        if conv:
            for c in conv:
                out.append(
                    f'- `{c["name"]}` converted from {", ".join(f"`{f}`" for f in c["from"])} (`{c["kind"]}`), '
                    f'by the converter named in `engine/models/manifest.toml` (scriptrs `dev-tools/nemo/export_native.py`).'
                )
        else:
            out.append(
                '- None: the files are the upstream publication, verified byte for byte against the manifest hashes.'
            )
    out += ['', '## Measured results', '']
    out += [f'- {r}' for r in results] or ['not measured yet']
    out += ['', '## Files (sha256)', '']
    for rev, hashes, _ in revs:
        out += [f'### `{rev.revision}`', '', '| file | bytes | sha256 |', '|---|---|---|']
        out += [
            f'| `{f}` | {(rev.src / f).stat().st_size} | `{hashes.get(f, "not computed (dry run)")}` |'
            for f in rev.files
        ]
        out.append('')
    return '\n'.join(out)


def render_readme(summaries: list[dict]) -> str:
    """The top-level catalog README with one table row per summarised set."""
    out = [
        '# OpenTranscribe models',
        '',
        "Back-up of the models OpenTranscribe's engine uses, plus the converted (engine-native) exports. One folder per set, "
        '`<set>/<revision>/` holding the files and `<set>/MODEL_CARD.md` the card. Files are real copies, verified by sha256.',
        '',
        '| Set | Task | Precision | Revisions | Size | Licence | Card |',
        '|---|---|---|---|---|---|---|',
    ]
    for s in sorted(summaries, key=lambda x: x['name']):
        out.append(
            f'| {s["name"]} | {s["task"]} | {s["precision"]} | {s["revisions"]} | {s["size_gb"]:.2f} GB | {s["licence"]} | [MODEL_CARD.md]({s["name"]}/MODEL_CARD.md) |'
        )
    out += [
        '',
        '## Re-running',
        '',
        'The sets are copied from `/mnt/nvm/repos/transcribe-app/models/engine`. Precision exports made later (INT8 `*-i8` dirs and similar) '
        'are added by re-running the same command; it is incremental and never deletes anything here:',
        '',
        '```',
        'cd /mnt/nvm/repos/transcribe-app && scripts/ops/models-backup.py --dest /mnt/nas/ai/models/opentranscribe',
        '```',
        '',
    ]
    return '\n'.join(out)


def git_commit() -> str:
    """Short commit of the repository this script runs from."""
    r = subprocess.run(
        ['git', '-C', str(REPO), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True
    )
    return r.stdout.strip() or 'unknown'


def engine_version() -> str:
    """Engine crate version from engine/Cargo.toml."""
    m = re.search(r'^version\s*=\s*"([^"]+)"', (REPO / 'engine/Cargo.toml').read_text(), re.M)
    return m.group(1) if m else 'unknown'


def load_summaries(dest: Path) -> list[dict]:
    """Summaries written by earlier runs, so a partial run keeps the full table."""
    return [json.loads(p.read_text()) for p in sorted(dest.glob('*/.summary.json'))]


def run(args: argparse.Namespace) -> int:
    """Copy, verify and document the selected sets; 0 ok, 1 mismatch, 2 no rsync."""
    manifest = tomllib.loads((REPO / 'engine/models/manifest.toml').read_text())
    units = select(discover(args.cache, manifest), args.sets)
    dest: Path = args.dest
    if args.dry_run:
        for u in units:
            for r in u.revs:
                size = sum((r.src / f).stat().st_size for f in r.files)
                print(
                    f'[dry-run] {u.name}/{r.revision}: {len(r.files)} files, {size / 1e9:.2f} GB -> {dest / u.name / r.revision}'
                )
        return 0
    if not shutil.which('rsync'):
        print('rsync not found', file=sys.stderr)
        return 2
    failures: list[str] = []
    for u in units:
        sset = manifest['sets'].get(u.manifest_set, {})
        expected = expected_hashes(manifest, u.manifest_set)
        done = []
        for r in u.revs:
            dst = dest / u.name / r.revision
            dst.mkdir(parents=True, exist_ok=True)
            subprocess.run(sync(r.src, dst, False), check=True)
            hashes, errs = verify_rev(r, dst, expected if u.kind == 'hub' else {})
            failures += [f'{u.name}/{e}' for e in errs]
            print(
                f'{u.name}/{r.revision}: {"FAILED" if errs else "verified"} ({len(r.files)} files)',
                flush=True,
            )
            done.append((r, hashes, precision(r)))
        aliases = [
            u.name,
            u.name.removesuffix(EXPORT_SUFFIX),
            sset.get('repository', '').split('/')[-1],
        ]
        results = find_results(args.docs, [a for a in aliases if a])
        card = render_card(
            u, sset, done, commit=git_commit(), version=engine_version(), results=results
        )
        (dest / u.name / 'MODEL_CARD.md').write_text(card)
        size = sum((r.src / f).stat().st_size for r, _, _ in done for f in r.files)
        (dest / u.name / '.summary.json').write_text(
            json.dumps(
                {
                    'name': u.name,
                    'task': meta_for(u.name)[1],
                    'precision': ', '.join(sorted({p for *_, p in done})),
                    'revisions': len(done),
                    'size_gb': size / 1e9,
                    'licence': sset.get('license', 'unknown'),
                }
            )
        )
    (dest / 'README.md').write_text(render_readme(load_summaries(dest)))
    for f in failures:
        print(f'MISMATCH {f}', file=sys.stderr)
    return 1 if failures else 0


def main() -> int:
    """Parse arguments and run."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--dest', type=Path, required=True, help='catalog folder to copy into')
    ap.add_argument('--sets', default='all', help="comma-separated set names, or 'all' (default)")
    ap.add_argument(
        '--dry-run', action='store_true', help='list what would be copied; write nothing'
    )
    ap.add_argument(
        '--cache',
        type=Path,
        default=REPO / 'models/engine',
        help='engine model cache (default: %(default)s)',
    )
    ap.add_argument(
        '--docs',
        type=Path,
        default=REPO / 'docs/results/benchmarks',
        help='benchmark docs searched for measured rows',
    )
    return run(ap.parse_args())


if __name__ == '__main__':
    sys.exit(main())
