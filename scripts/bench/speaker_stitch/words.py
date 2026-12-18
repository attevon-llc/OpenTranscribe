"""Word-level timings of the AMI / ICSI NXT annotations, keyed by the RTTM speaker ids.

Each NXT ``<meeting>.<agent>.words.xml`` holds one channel's timed words (and timed vocal
sounds such as laughter, which are audible and so also block a cut). The agent letter is
mapped to the RTTM speaker whose segments overlap its words most, so no corpus metadata
parsing is needed and the same code serves both corpora. The annotation trees are read only.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from defusedxml.ElementTree import parse as parse_xml

Interval = tuple[float, float]
WordsLoader = Callable[[str, str, list[tuple[float, float, str]]], dict[str, list[Interval]]]

ANNOTATIONS = {
    'ami': Path('/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/words'),
    'icsi': Path('/mnt/nas/opentranscribe-benchmarks/icsi/ICSI_plus_NXT/ICSIplus/Words'),
}


def _timed_events(path: Path) -> list[Interval]:
    out: list[Interval] = []
    for el in parse_xml(path).getroot():
        try:
            s, e = float(el.get('starttime', '')), float(el.get('endtime', ''))
        except ValueError:
            continue
        if e > s:
            out.append((s, e))
    return sorted(out)


def _covered(events: list[Interval], turns: list[Interval]) -> float:
    """Seconds of ``events`` lying inside ``turns`` (both sorted)."""
    total, j = 0.0, 0
    for s, e in events:
        while j < len(turns) and turns[j][1] <= s:
            j += 1
        k = j
        while k < len(turns) and turns[k][0] < e:
            total += min(e, turns[k][1]) - max(s, turns[k][0])
            k += 1
    return total


def load_words(
    dataset: str, meeting: str, turns: list[tuple[float, float, str]]
) -> dict[str, list[Interval]]:
    """Timed word intervals per RTTM speaker for one meeting (empty if no annotation)."""
    directory = ANNOTATIONS[dataset]
    by_spk: dict[str, list[Interval]] = {}
    for s, e, spk in turns:
        by_spk.setdefault(spk, []).append((s, e))
    spans = {spk: sorted(v) for spk, v in by_spk.items()}
    out: dict[str, list[Interval]] = {}
    for path in sorted(directory.glob(f'{meeting}.*.words.xml')):
        events = _timed_events(path)
        if not events:
            continue
        best = max(spans, key=lambda k: (_covered(events, spans[k]), k))
        out.setdefault(best, []).extend(events)
    return {k: sorted(v) for k, v in out.items()}
