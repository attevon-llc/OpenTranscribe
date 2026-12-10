"""Per-surface old-vs-new table for update-visual-baselines.sh (report_changes).

Reads OT_BEFORE_DIR / OT_AFTER_DIR / OT_OUT_DIR / OT_E2E_DIR / OT_SURFACES, prints the
table and writes report.tsv plus an old/new/diff image per changed surface. Pure image maths
(numpy + PIL + the suite's own ``_visual_diff``), so it runs without the backend venv.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def load(path: Path) -> np.ndarray:
    """Read an image as an RGB uint8 array."""
    with Image.open(path) as img:
        return np.asarray(img.convert('RGB'), dtype=np.uint8)


def write_diff(a: np.ndarray, b: np.ndarray, path: Path, noise_threshold: int) -> None:
    """Red overlay on the NEW image wherever a pixel differs beyond the noise floor."""
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    canvas = a.copy()
    delta = np.abs(a[:h, :w].astype(np.int16) - b[:h, :w].astype(np.int16))
    mask = np.any(delta > noise_threshold, axis=-1)
    region = canvas[:h, :w]
    region[mask] = (region[mask] * 0.35).astype(np.uint8)
    region[mask, 0] = 255
    Image.fromarray(canvas).save(path)


def main() -> None:
    """Diff every selected surface against its snapshot, print the table, write report.tsv."""
    # The suite's own comparison, imported rather than re-implemented so the report and the
    # suite cannot disagree about what counts as a change.
    sys.path.insert(0, os.environ['OT_E2E_DIR'])
    from _visual_diff import CHANNEL_NOISE_THRESHOLD, DIFF_TOLERANCE, diff_fraction

    before = Path(os.environ['OT_BEFORE_DIR'])
    after = Path(os.environ['OT_AFTER_DIR'])
    out = Path(os.environ['OT_OUT_DIR'])
    surfaces = os.environ['OT_SURFACES'].split()
    out.mkdir(parents=True, exist_ok=True)

    rows = []
    for name in sorted(f'{s}-{t}' for s in surfaces for t in ('light', 'dark')):
        new_path = after / f'{name}.png'
        old_path = before / f'{name}.png'
        if not new_path.exists():
            rows.append((name, 'NOT CAPTURED', '', ''))
            continue
        if not old_path.exists():
            rows.append((name, 'NEW', '', str(new_path)))
            continue
        new_img, old_img = load(new_path), load(old_path)
        fraction = diff_fraction(new_img, old_img)
        if fraction == 0.0:
            rows.append((name, 'identical', '0.0000%', ''))
            continue
        diff_path = out / f'{name}.diff.png'
        write_diff(new_img, old_img, diff_path, CHANNEL_NOISE_THRESHOLD)
        (out / f'{name}.new.png').write_bytes(new_path.read_bytes())
        (out / f'{name}.old.png').write_bytes(old_path.read_bytes())
        status = 'CHANGED' if fraction > DIFF_TOLERANCE else 'changed (within tolerance)'
        rows.append((name, status, f'{fraction:.4%}', str(diff_path)))

    width = max(len(r[0]) for r in rows) if rows else 20
    print()
    print(f'{"surface":<{width}}  {"status":<28}  {"differs":>10}')
    print('-' * (width + 44))
    for name, status, pct, _ in rows:
        print(f'{name:<{width}}  {status:<28}  {pct:>10}')
    print()
    paths = [r[3] for r in rows if r[3]]
    if paths:
        print('Images written for review (old / new / diff side by side):')
        print(f'  {out}')
        for p in paths:
            print(f'    {p}')
    else:
        print('No pixels changed on any selected surface.')
    print()
    (out / 'report.tsv').write_text(
        '\n'.join('\t'.join(r[:3]) for r in rows) + '\n', encoding='utf-8'
    )


if __name__ == '__main__':
    main()
