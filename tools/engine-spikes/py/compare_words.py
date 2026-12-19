"""Word-start gap between two ASR hypotheses of the same recording (S3: ct2rs variants against
faster-whisper). Words are matched by an LCS over normalised text (difflib), then the
distribution of `start` differences on matched, timed words is reported.

    python3 compare_words.py --reference fw/ES2004a.json --candidate ct2/ES2004a.json
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import statistics
from pathlib import Path
from typing import Any


def normalise(word: str) -> str:
    """Lower-case and strip everything but letters and digits."""
    return re.sub(r'[^\w]', '', word.lower())


def matched_pairs(
    reference: list[dict[str, Any]], candidate: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Reference/candidate word pairs on the longest common subsequence of normalised text."""
    ref_text = [normalise(w['w']) for w in reference]
    cand_text = [normalise(w['w']) for w in candidate]
    matcher = difflib.SequenceMatcher(a=ref_text, b=cand_text, autojunk=False)
    pairs = []
    for block in matcher.get_matching_blocks():
        pairs.extend(
            (reference[block.a + k], candidate[block.b + k])
            for k in range(block.size)
            if ref_text[block.a + k]
        )
    return pairs


def _pct(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return float('nan')
    rank = p * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (rank - low)


def compare(reference: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Summary of the start/end gaps (candidate minus reference, seconds)."""
    pairs = matched_pairs(reference['words'], candidate['words'])
    starts, ends = [], []
    for ref, cand in pairs:
        if None in (ref['start'], cand['start'], ref['end'], cand['end']):
            continue
        starts.append(cand['start'] - ref['start'])
        ends.append(cand['end'] - ref['end'])
    abs_starts = sorted(abs(x) for x in starts)
    return {
        'recording_id': reference['recording_id'],
        'reference_words': len(reference['words']),
        'candidate_words': len(candidate['words']),
        'matched': len(pairs),
        'timed_matched': len(starts),
        'match_rate': len(pairs) / max(len(reference['words']), 1),
        'start_gap_median_s': statistics.median(starts) if starts else None,
        'start_gap_abs_median_s': statistics.median(abs_starts) if abs_starts else None,
        'start_gap_abs_p95_s': _pct(abs_starts, 0.95) if abs_starts else None,
        'end_gap_median_s': statistics.median(ends) if ends else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    args = parser.parse_args()
    summary = compare(
        json.loads(args.reference.read_text()), json.loads(args.candidate.read_text())
    )
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
