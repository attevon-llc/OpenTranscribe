"""Render a conversation manifest to 16 kHz mono WAV plus the exact reference RTTM.

The manifest is the single source of truth: rendering reads only its integer-sample
placements and the source audio, never a random generator, so the same manifest and the same
numpy build give the same WAV bytes (the manifest records the audio sha256 to check).
"""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from .audio import SAMPLE_RATE, apply_fades, normalise_rms, read_samples, sha256_file, write_wav
from .compose import LEAD_S, Placement, speaker_labels

SCHEMA = 'ot-speaker-stitch/v1'


def build_manifest(
    name: str,
    keys: list[str],
    placements: list[Placement],
    stats: dict[str, Any],
    sources: list[str],
    clip_rules: dict[str, float],
    loudness_dbfs: float,
    fade_ms: float,
) -> dict[str, Any]:
    """Assemble the manifest dict (without the output hashes, added by :func:`render`)."""
    total = max(p.offset + p.n_samples for p in placements) + int(LEAD_S * SAMPLE_RATE)
    return {
        'schema': SCHEMA,
        'name': name,
        'sample_rate': SAMPLE_RATE,
        'sources': sources,
        'clip_rules': clip_rules,
        'loudness_dbfs': loudness_dbfs,
        'fade_ms': fade_ms,
        'total_samples': total,
        'duration_s': total / SAMPLE_RATE,
        'compose': stats['params'],
        'stats': {k: v for k, v in stats.items() if k != 'params'},
        'speakers': [
            {'label': lab, 'speaker_key': key}
            for lab, key in zip(speaker_labels(len(keys)), keys, strict=True)
        ],
        'placements': [p.to_json() for p in placements],
    }


def rttm_text(manifest: dict[str, Any]) -> str:
    """Reference RTTM: one line per placed clip, times exact to the sample."""
    uri = manifest['name']
    lines = [
        'SPEAKER {} 1 {:.6f} {:.6f} <NA> <NA> {} <NA> <NA>'.format(
            uri, p['offset'] / SAMPLE_RATE, p['n_samples'] / SAMPLE_RATE, p['label']
        )
        for p in sorted(manifest['placements'], key=lambda q: (q['offset'], q['label']))
    ]
    return '\n'.join(lines) + '\n'


def source_hashes(root: Path) -> dict[str, str]:
    """Map ``audio_rel`` to its sha256 from the corpus ``MANIFEST.tsv``."""
    with (root / 'MANIFEST.tsv').open(newline='') as f:
        return {r['audio_path']: r['sha256'] for r in csv.DictReader(f, delimiter='\t')}


def render_samples(manifest: dict[str, Any], root: Path, hash_sources: bool = False) -> np.ndarray:
    """Mix every placement of ``manifest`` into one float64 buffer.

    Raises:
        ValueError: a source file's sha256 differs from the manifest.
    """
    known = source_hashes(root)
    seen: set[str] = set()
    out = np.zeros(manifest['total_samples'], dtype=np.float64)
    fade = int(manifest['fade_ms'] * SAMPLE_RATE / 1000)
    for p in manifest['placements']:
        rel = p['audio_rel']
        if rel not in seen:
            seen.add(rel)
            actual = sha256_file(root / rel) if hash_sources else known.get(rel)
            if actual != p['source_sha256']:
                raise ValueError(f'{rel}: sha256 {actual} != manifest {p["source_sha256"]}')
        clip = read_samples(root / rel, p['src_start'], p['n_samples'])
        clip = apply_fades(normalise_rms(clip, manifest['loudness_dbfs']), fade)
        out[p['offset'] : p['offset'] + p['n_samples']] += clip
    return out


def render(
    manifest: dict[str, Any], root: Path, out_dir: Path, hash_sources: bool = False
) -> dict[str, str]:
    """Write ``<name>.wav`` and ``<name>.rttm`` into ``out_dir``; return their sha256 values."""
    name = manifest['name']
    audio_sha = write_wav(out_dir / f'{name}.wav', render_samples(manifest, root, hash_sources))
    text = rttm_text(manifest)
    (out_dir / f'{name}.rttm').write_text(text)
    return {'audio_sha256': audio_sha, 'rttm_sha256': hashlib.sha256(text.encode()).hexdigest()}
