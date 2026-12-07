"""Render a conversation manifest to 16 kHz mono WAV plus the exact reference RTTM.

The manifest is the single source of truth: rendering reads only its integer-sample
placements, bed segments and gains, plus the source audio, never a random generator or an
external tool, so the same manifest and the same numpy build give the same WAV bytes (the
manifest records the audio sha256 to check).

Mix: a room-tone bed (equal-power crossfaded segments) runs under the whole file. Each clip
fades in over its pre-roll and out over its post-roll with equal-power ramps while the bed
fades the complementary way, so every cut moves between speech and room tone, never to
silence. The RTTM lists each clip's *core* (first word start to last word end); where cores
overlap in time the RTTM overlaps too, and both voices are audible in the render.
"""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from .audio import SAMPLE_RATE, read_samples, sha256_file, write_wav
from .bed import XFADE_S
from .compose import Placement, speaker_labels

SCHEMA = 'ot-speaker-stitch/v2'


def build_manifest(
    name: str,
    keys: list[str],
    placements: list[Placement],
    bed: list[dict[str, Any]],
    stats: dict[str, Any],
    sources: list[str],
    clip_rules: dict[str, float],
    audio_rules: dict[str, float],
) -> dict[str, Any]:
    """Assemble the manifest dict (without the output hashes, added by :func:`render`)."""
    total = stats['total_samples']
    return {
        'schema': SCHEMA,
        'name': name,
        'sample_rate': SAMPLE_RATE,
        'sources': sources,
        'clip_rules': clip_rules,
        'audio_rules': audio_rules,
        'total_samples': total,
        'duration_s': total / SAMPLE_RATE,
        'compose': stats['params'],
        'stats': {k: v for k, v in stats.items() if k not in ('params', 'total_samples')},
        'speakers': [
            {'label': lab, 'speaker_key': key}
            for lab, key in zip(speaker_labels(len(keys)), keys, strict=True)
        ],
        'placements': [p.to_json() for p in placements],
        'bed': bed,
    }


def rttm_text(manifest: dict[str, Any]) -> str:
    """Reference RTTM: one line per placed clip core, times exact to the sample."""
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


def _ramp(n: int) -> np.ndarray:
    """Equal-power fade-in ramp ``sin``; its mirror ``cos`` is the complementary fade-out."""
    return np.sin(0.5 * np.pi * (np.arange(n) + 0.5) / n)


def _bed_track(manifest: dict[str, Any], root: Path) -> np.ndarray:
    out = np.zeros(manifest['total_samples'], dtype=np.float64)
    xfade = int(XFADE_S * SAMPLE_RATE)
    up = _ramp(xfade)
    last = len(manifest['bed']) - 1
    for i, seg in enumerate(manifest['bed']):
        x = read_samples(root / seg['audio_rel'], seg['src_start'], seg['n_samples'])
        x = x * 10.0 ** (seg['gain_db'] / 20.0)
        if i > 0:
            x[:xfade] *= up
        if i < last:
            x[-xfade:] *= up[::-1]
        end = min(seg['offset'] + len(x), len(out))
        out[seg['offset'] : end] += x[: end - seg['offset']]
    return out


def render_samples(manifest: dict[str, Any], root: Path, hash_sources: bool = False) -> np.ndarray:
    """Mix the bed and every placement of ``manifest`` into one float64 buffer.

    Raises:
        ValueError: a source file's sha256 differs from the manifest.
    """
    known = source_hashes(root)
    seen: set[str] = set()
    for rec in [*manifest['placements'], *manifest['bed']]:
        rel = rec['audio_rel']
        if rel not in seen:
            seen.add(rel)
            actual = sha256_file(root / rel) if hash_sources else known.get(rel)
            if actual != rec['source_sha256']:
                raise ValueError(f'{rel}: sha256 {actual} != manifest {rec["source_sha256"]}')
    bed = _bed_track(manifest, root)
    speech = np.zeros_like(bed)
    cover = np.zeros_like(bed)
    for p in manifest['placements']:
        start = p['offset'] - p['pre']
        n = p['pre'] + p['n_samples'] + p['post']
        clip = read_samples(root / p['audio_rel'], p['src_start'] - p['pre'], n)
        env = np.ones(n)
        env[: p['pre']] = _ramp(p['pre'])
        env[n - p['post'] :] = _ramp(p['post'])[::-1]
        speech[start : start + n] += clip * env * 10.0 ** (p['gain_db'] / 20.0)
        cover[start : start + n] = np.maximum(cover[start : start + n], env)
    mixed: np.ndarray = speech + bed * np.sqrt(np.clip(1.0 - cover * cover, 0.0, 1.0))
    return mixed


def render(
    manifest: dict[str, Any], root: Path, out_dir: Path, hash_sources: bool = False
) -> dict[str, str]:
    """Write ``<name>.wav`` and ``<name>.rttm`` into ``out_dir``; return their sha256 values."""
    name = manifest['name']
    audio_sha = write_wav(out_dir / f'{name}.wav', render_samples(manifest, root, hash_sources))
    text = rttm_text(manifest)
    (out_dir / f'{name}.rttm').write_text(text)
    return {'audio_sha256': audio_sha, 'rttm_sha256': hashlib.sha256(text.encode()).hexdigest()}
